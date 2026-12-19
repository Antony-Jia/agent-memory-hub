#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

#[cfg(unix)]
mod harness;

use serde::Serialize;
use std::fs::{self, OpenOptions};
use std::io::{Read, Write};
use std::net::{Ipv4Addr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};
use tauri::{Manager, State};

#[derive(Clone, Serialize)]
struct LocalApiConfig {
    api_base: String,
    token: String,
    managed: bool,
    log_path: String,
}

#[derive(Default)]
struct SidecarState {
    child: Mutex<Option<Child>>,
    config: Mutex<Option<LocalApiConfig>>,
    error: Mutex<Option<String>>,
    pending_port: Mutex<Option<u16>>,
    pending_token: Mutex<Option<String>>,
}

#[cfg(unix)]
fn terminate_child_tree(child: &mut Child) {
    // PyInstaller's onefile binary uses a tiny parent bootloader and a child
    // Python process. Killing only the parent leaves the actual API orphaned,
    // so Unix builds place the sidecar in its own process group and signal the
    // whole group. The group id is the originally spawned process id.
    let pid = child.id() as i32;
    unsafe {
        libc::kill(-pid, libc::SIGTERM);
    }
    let deadline = Instant::now() + Duration::from_secs(2);
    while Instant::now() < deadline {
        match child.try_wait() {
            Ok(Some(_)) => return,
            Ok(None) => thread::sleep(Duration::from_millis(50)),
            Err(_) => break,
        }
    }
    unsafe {
        libc::kill(-pid, libc::SIGKILL);
    }
    let _ = child.kill();
    let _ = child.wait();
}

#[cfg(not(unix))]
fn terminate_child_tree(child: &mut Child) {
    let _ = child.kill();
    let _ = child.wait();
}

fn terminate_owned_child(state: &SidecarState) {
    if let Ok(mut guard) = state.child.lock() {
        if let Some(mut child) = guard.take() {
            terminate_child_tree(&mut child);
        }
    }
}

impl Drop for SidecarState {
    fn drop(&mut self) {
        terminate_owned_child(self);
    }
}

#[derive(Serialize)]
struct LocalApiConfigResult {
    api_base: Option<String>,
    token: Option<String>,
    managed: bool,
    log_path: Option<String>,
    error: Option<String>,
}


fn chronoless_random_suffix() -> String {
    use std::time::{SystemTime, UNIX_EPOCH};
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|value| value.as_nanos()).unwrap_or(0);
    format!("{:x}", nanos)
}

fn data_dir() -> PathBuf {
    let home = std::env::var_os("HOME")
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("USERPROFILE").map(PathBuf::from))
        .unwrap_or_else(|| PathBuf::from("."));
    if cfg!(target_os = "macos") || cfg!(target_os = "windows") || cfg!(target_os = "linux") {
        // The Python service currently uses the macOS-style per-user path on all
        // desktop platforms. Keep this aligned with services/core/database/store.py.
        home.join("Library").join("Application Support").join("AgentMemoryHub")
    } else {
        home.join(".agent-memory-hub")
    }
}

fn settings_path() -> PathBuf {
    data_dir().join("config").join("settings.json")
}

fn runtime_path() -> PathBuf {
    data_dir().join("config").join("desktop-runtime.json")
}

fn log_path() -> PathBuf {
    data_dir().join("logs").join("api-sidecar.log")
}

fn read_settings_value(key: &str) -> Option<serde_json::Value> {
    let text = fs::read_to_string(settings_path()).ok()?;
    serde_json::from_str::<serde_json::Value>(&text).ok()?.get(key).cloned()
}

fn read_token() -> Option<String> {
    read_settings_value("api_token")?.as_str().map(str::to_string)
}

fn read_instance_id() -> Option<String> {
    read_settings_value("instance_id")?.as_str().map(str::to_string)
}

fn read_runtime_port() -> Option<u16> {
    let text = fs::read_to_string(runtime_path()).ok()?;
    serde_json::from_str::<serde_json::Value>(&text).ok()?.get("port")?.as_u64()?.try_into().ok()
}

fn write_runtime_port(port: u16, pid: Option<u32>) {
    let path = runtime_path();
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    // Deliberately do not persist the bearer token here. It remains only in the
    // Python service's permission-protected settings file and process memory.
    let pid_text = pid.map(|value| value.to_string()).unwrap_or_else(|| "null".to_string());
    let _ = fs::write(path, format!("{{\n  \"port\": {},\n  \"pid\": {}\n}}\n", port, pid_text));
}

fn http_get(port: u16, path: &str, token: Option<&str>) -> Option<(u16, String)> {
    let mut stream = TcpStream::connect((Ipv4Addr::LOCALHOST, port)).ok()?;
    stream.set_read_timeout(Some(Duration::from_millis(700))).ok()?;
    stream.set_write_timeout(Some(Duration::from_millis(700))).ok()?;
    let auth = token
        .map(|value| format!("x-amh-token: {}\r\n", value))
        .unwrap_or_default();
    let request = format!(
        "GET {} HTTP/1.1\r\nHost: 127.0.0.1:{}\r\n{}Connection: close\r\n\r\n",
        path, port, auth
    );
    stream.write_all(request.as_bytes()).ok()?;
    let mut response = String::new();
    stream.read_to_string(&mut response).ok()?;
    let status = response
        .split_whitespace()
        .nth(1)
        .and_then(|value| value.parse::<u16>().ok())?;
    Some((status, response))
}

fn probe_service(port: u16, token: Option<&str>) -> bool {
    let Some((health_status, health_response)) = http_get(port, "/api/v1/health", None) else {
        return false;
    };
    if health_status != 200 {
        return false;
    }
    let Some((_, health_json)) = health_response.split_once("\r\n\r\n") else {
        return false;
    };
    let Ok(health) = serde_json::from_str::<serde_json::Value>(health_json) else {
        return false;
    };
    if health.get("service").and_then(|value| value.as_str()) != Some("agent-memory-hub")
        || health.get("protocol_version").and_then(|value| value.as_str()) != Some("v1")
    {
        return false;
    }
    // A token proves access to the same local settings file. When the service
    // also exposes its instance id, require it to match that file as defense
    // against accidentally attaching to another user's copied configuration.
    let service_instance = health.get("instance_id").and_then(|value| value.as_str());
    let local_instance = read_instance_id();
    if let (Some(service_instance), Some(local_instance)) = (service_instance, local_instance.as_deref()) {
        if service_instance != local_instance {
            return false;
        }
    }
    let Some((dashboard_status, _)) = http_get(port, "/api/v1/dashboard", token) else {
        return false;
    };
    dashboard_status == 200
}

fn port_is_free(port: u16) -> bool {
    TcpListener::bind((Ipv4Addr::LOCALHOST, port)).is_ok()
}

fn choose_port() -> Option<u16> {
    TcpListener::bind((Ipv4Addr::LOCALHOST, 0))
        .ok()?
        .local_addr()
        .ok()
        .map(|address| address.port())
}

fn candidate_paths(app: &tauri::AppHandle) -> Vec<PathBuf> {
    let mut candidates = Vec::new();
    if let Some(value) = std::env::var_os("AMH_API_BIN") {
        candidates.push(PathBuf::from(value));
    }
    if let Ok(resource_dir) = app.path().resource_dir() {
        candidates.push(resource_dir.join("amh-api"));
        candidates.push(resource_dir.join("bin").join("amh-api"));
    }
    if let Ok(exe) = std::env::current_exe() {
        let mut current = exe.parent().map(Path::to_path_buf);
        while let Some(dir) = current {
            candidates.push(dir.join(".venv").join("bin").join("amh-api"));
            candidates.push(dir.join("resources").join("amh-api"));
            current = dir.parent().map(Path::to_path_buf);
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        let mut current = Some(cwd);
        while let Some(dir) = current {
            candidates.push(dir.join(".venv").join("bin").join("amh-api"));
            candidates.push(dir.join("resources").join("amh-api"));
            current = dir.parent().map(Path::to_path_buf);
        }
    }
    candidates
}

fn find_api_executable(app: &tauri::AppHandle) -> Option<PathBuf> {
    for candidate in candidate_paths(app) {
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    None
}

fn wait_for_service(port: u16, token: &str, timeout: Duration) -> bool {
    let started = Instant::now();
    while started.elapsed() < timeout {
        if probe_service(port, Some(token)) {
            return true;
        }
        thread::sleep(Duration::from_millis(150));
    }
    false
}

fn spawn_sidecar(app: &tauri::AppHandle, token: String) -> Result<(Child, u16), String> {
    let executable = find_api_executable(app).ok_or_else(|| {
        "managed Python API executable not found; set AMH_API_BIN or bundle resources/amh-api".to_string()
    })?;
    let port = choose_port().ok_or_else(|| "could not allocate a loopback port".to_string())?;
    if !port_is_free(port) {
        return Err("allocated loopback port became unavailable".to_string());
    }
    let logs = log_path();
    if let Some(parent) = logs.parent() {
        fs::create_dir_all(parent).map_err(|error| format!("create log directory failed: {error}"))?;
    }
    let stdout = OpenOptions::new().create(true).append(true).open(&logs)
        .map_err(|error| format!("open sidecar log failed: {error}"))?;
    let stderr = stdout.try_clone().map_err(|error| format!("clone sidecar log failed: {error}"))?;
    let mut command = Command::new(executable);
    command
        .env("AMH_HOST", "127.0.0.1")
        .env("AMH_PORT", port.to_string())
        .env("AMH_API_TOKEN", &token)
        .stdout(Stdio::from(stdout))
        .stderr(Stdio::from(stderr));
    #[cfg(unix)]
    unsafe {
        use std::os::unix::process::CommandExt;
        command.pre_exec(|| {
            if libc::setpgid(0, 0) == 0 {
                Ok(())
            } else {
                Err(std::io::Error::last_os_error())
            }
        });
    }
    let child = command
        .spawn()
        .map_err(|error| format!("spawn Python API sidecar failed: {error}"))?;
    Ok((child, port))
}

fn bootstrap(app: &tauri::AppHandle, state: &SidecarState) {
    let existing_token = read_token();
    let mut ports = vec![8765u16];
    if let Some(port) = read_runtime_port() {
        ports.insert(0, port);
    }
    ports.dedup();
    if let Some(token) = existing_token.clone() {
        for port in ports {
            if probe_service(port, Some(&token)) {
                let config = LocalApiConfig {
                    api_base: format!("http://127.0.0.1:{}", port),
                    token,
                    managed: false,
                    log_path: log_path().display().to_string(),
                };
                *state.config.lock().unwrap() = Some(config);
                return;
            }
        }
    }

    let token = existing_token.unwrap_or_else(|| {
        // The Python API persists this first-launch value in its protected
        // settings file. Use operating-system randomness rather than time or a
        // predictable process identifier.
        let random = (|| {
            let mut file = fs::File::open("/dev/urandom").ok()?;
            let mut bytes = [0u8; 32];
            file.read_exact(&mut bytes).ok()?;
            Some(bytes.iter().map(|byte| format!("{:02x}", byte)).collect::<String>())
        })();
        random.unwrap_or_else(|| format!("amh-{}-{}", std::process::id(), chronoless_random_suffix()))
    });
    match spawn_sidecar(app, token.clone()) {
        Ok((child, port)) => {
            *state.pending_port.lock().unwrap() = Some(port);
            *state.pending_token.lock().unwrap() = Some(token.clone());
            if wait_for_service(port, &token, Duration::from_secs(180)) {
                let pid = child.id();
                write_runtime_port(port, Some(pid));
                *state.child.lock().unwrap() = Some(child);
                *state.config.lock().unwrap() = Some(LocalApiConfig {
                    api_base: format!("http://127.0.0.1:{}", port),
                    token,
                    managed: true,
                    log_path: log_path().display().to_string(),
                });
            } else {
                *state.child.lock().unwrap() = Some(child);
                *state.error.lock().unwrap() = Some(format!(
                    "Python API sidecar is still starting; see {}",
                    log_path().display()
                ));
            }
        }
        Err(error) => {
            *state.error.lock().unwrap() = Some(error);
        }
    }
}

#[tauri::command]
fn local_api_config(state: State<'_, Arc<SidecarState>>) -> LocalApiConfigResult {
    if let Some(config) = state.config.lock().unwrap().clone() {
        return LocalApiConfigResult {
            api_base: Some(config.api_base),
            token: Some(config.token),
            managed: config.managed,
            log_path: Some(config.log_path),
            error: None,
        };
    }

    // First launch can spend a long time in PyInstaller extraction, database
    // migration, or transcript backfill. Do not make that a permanent bootstrap
    // failure: remember the owned child port/token and re-probe whenever the
    // frontend asks again.
    let pending_port = state.pending_port.lock().unwrap().clone();
    let pending_token = state.pending_token.lock().unwrap().clone();
    if let (Some(port), Some(token)) = (pending_port, pending_token) {
        if probe_service(port, Some(&token)) {
            let pid = state.child.lock().unwrap().as_ref().map(|child| child.id());
            write_runtime_port(port, pid);
            let config = LocalApiConfig {
                api_base: format!("http://127.0.0.1:{}", port),
                token,
                managed: true,
                log_path: log_path().display().to_string(),
            };
            *state.error.lock().unwrap() = None;
            *state.config.lock().unwrap() = Some(config.clone());
            return LocalApiConfigResult {
                api_base: Some(config.api_base),
                token: Some(config.token),
                managed: true,
                log_path: Some(config.log_path),
                error: None,
            };
        }
    }

    LocalApiConfigResult {
        api_base: None,
        token: None,
        managed: false,
        log_path: Some(log_path().display().to_string()),
        error: state.error.lock().unwrap().clone(),
    }
}

fn main() {
    let builder = tauri::Builder::default();
    #[cfg(unix)]
    let builder = builder.manage(harness::Harness::default())
        .invoke_handler(tauri::generate_handler![
            local_api_config, harness::harness_folder, harness::harness_available, harness::harness_start,
            harness::harness_input, harness::harness_resize, harness::harness_stop
        ]);
    #[cfg(not(unix))]
    let builder = builder.invoke_handler(tauri::generate_handler![local_api_config]);
    let app = builder
        .manage(Arc::new(SidecarState::default()))
        .setup(|app| {
            let state = app.state::<Arc<SidecarState>>().inner().clone();
            let app_handle = app.handle().clone();
            thread::spawn(move || bootstrap(&app_handle, &state));
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building tauri application");
    app.run(|app_handle, event| {
        if matches!(event, tauri::RunEvent::Exit) {
            // Tauri exits the process directly after the event loop, so normal
            // Drop implementations are not a reliable child-process cleanup
            // hook. Kill only the sidecar owned by this app instance here.
            #[cfg(unix)]
            app_handle.state::<harness::Harness>().stop(None);
            terminate_owned_child(&app_handle.state::<Arc<SidecarState>>());
        }
    });
}
