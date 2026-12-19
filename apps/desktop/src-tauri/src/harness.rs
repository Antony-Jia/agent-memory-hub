//! Interactive, user-initiated CLI sessions. No shell or HTTP execution endpoint.
use serde::Serialize;
use std::{
    env,
    fs::File,
    io::{self, Read, Write},
    os::unix::{
        fs::PermissionsExt,
        io::{AsRawFd, FromRawFd},
        process::CommandExt,
    },
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{
        atomic::{AtomicBool, AtomicU32, Ordering},
        mpsc, Arc, Mutex,
    },
    thread,
    time::{Duration, Instant},
};
use tauri::{ipc::Channel, State};

const AGENTS: [&str; 3] = ["codex", "agy", "pi"];
static NEXT_ID: AtomicU32 = AtomicU32::new(1);

struct Session {
    id: u32,
    child: Child,
    master: File,
    input: mpsc::SyncSender<String>,
}

#[derive(Default, Clone)]
pub struct Harness(Arc<Mutex<Option<Session>>>);

#[derive(Serialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum Update {
    Data { bytes: Vec<u8> },
    Exit { code: Option<i32> },
    Error { message: String },
}

fn paths() -> Vec<PathBuf> {
    let mut dirs: Vec<_> = env::split_paths(&env::var_os("PATH").unwrap_or_default())
        .filter(|dir| dir.is_absolute())
        .collect();
    if let Some(home) = env::var_os("HOME") {
        let home = PathBuf::from(home);
        dirs.extend(
            [
                ".local/bin",
                ".npm-global/bin",
                ".cargo/bin",
                ".volta/bin",
                ".bun/bin",
            ]
            .map(|dir| home.join(dir)),
        );
    }
    dirs.extend(["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"].map(PathBuf::from));
    dirs
}

fn binary(agent: &str, dirs: &[PathBuf]) -> Option<PathBuf> {
    if !AGENTS.contains(&agent) {
        return None;
    }
    dirs.iter().map(|dir| dir.join(agent)).find(|p| {
        p.metadata()
            .is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
    })
}

#[tauri::command]
pub async fn harness_folder() -> Result<Option<String>, String> {
    #[cfg(target_os = "macos")]
    {
        tauri::async_runtime::spawn_blocking(|| {
            // Fixed script, no paths or user input are interpolated.
            let output = Command::new("/usr/bin/osascript")
                .args([
                    "-e",
                    r#"POSIX path of (choose folder with prompt "选择 Agent 工作目录")"#,
                ])
                .output()
                .map_err(|e| e.to_string())?;
            if output.status.success() {
                Ok(Some(
                    String::from_utf8_lossy(&output.stdout)
                        .trim_end_matches('\n')
                        .to_owned(),
                ))
            } else if String::from_utf8_lossy(&output.stderr).contains("-128") {
                Ok(None)
            } else {
                Err("无法选择工作目录".into())
            }
        })
        .await
        .map_err(|e| e.to_string())?
    }
    #[cfg(not(target_os = "macos"))]
    Err("请手动填写绝对路径".into())
}

#[tauri::command]
pub fn harness_available() -> Vec<&'static str> {
    let dirs = paths();
    AGENTS
        .into_iter()
        .filter(|name| binary(name, &dirs).is_some())
        .collect()
}

fn size(cols: u16, rows: u16) -> libc::winsize {
    libc::winsize {
        ws_row: rows.clamp(4, 300),
        ws_col: cols.clamp(20, 600),
        ws_xpixel: 0,
        ws_ypixel: 0,
    }
}

fn interactive(agent: &str, cwd: &Path, prompt: &str) -> Result<Command, String> {
    if !cwd.is_absolute() || !cwd.is_dir() {
        return Err("请选择存在的绝对工作目录".into());
    }
    if prompt.trim().is_empty()
        || prompt.len() > 96 * 1024
        || prompt
            .chars()
            .any(|c| c.is_control() && !matches!(c, '\n' | '\r' | '\t'))
    {
        return Err("首条消息为空、含控制字符或超过 96 KiB，请精简后重试".into());
    }
    command_for(agent, cwd, prompt, paths())
}

fn command_for(
    agent: &str,
    cwd: &Path,
    prompt: &str,
    dirs: Vec<PathBuf>,
) -> Result<Command, String> {
    let exe = binary(agent, &dirs).ok_or("未找到可用的 CLI，请检查安装和 PATH")?;
    let mut cmd = Command::new(exe);
    cmd.current_dir(cwd)
        .env("PWD", cwd)
        .env("PATH", env::join_paths(dirs).map_err(|e| e.to_string())?)
        .env("TERM", "xterm-256color")
        .env("COLORTERM", "truecolor")
        .env_remove("AMH_API_TOKEN")
        .env_remove("VITE_AMH_TOKEN")
        .env_remove("CODEX_THREAD_ID")
        .env_remove("CODEX_INTERNAL_ORIGINATOR_OVERRIDE");
    // Pass exactly one message. Keep stdin attached to the terminal for approvals and follow-ups.
    cmd.arg(if agent == "agy" {
        "--prompt-interactive"
    } else {
        "--"
    })
    .arg(prompt);
    Ok(cmd)
}

fn spawn_terminal(mut cmd: Command, cols: u16, rows: u16) -> io::Result<(Child, File, File, File)> {
    let (mut master, mut slave) = (-1, -1);
    let mut ws = size(cols, rows);
    // openpty returns two owned descriptors. Only the slave becomes child stdio.
    let (master, slave) = unsafe {
        if libc::openpty(
            &mut master,
            &mut slave,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            &mut ws,
        ) < 0
        {
            return Err(io::Error::last_os_error());
        }
        (File::from_raw_fd(master), File::from_raw_fd(slave))
    };
    for fd in [master.as_raw_fd(), slave.as_raw_fd()] {
        if unsafe { libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC) } < 0 {
            return Err(io::Error::last_os_error());
        }
    }
    let reader = master.try_clone()?;
    let writer = master.try_clone()?;
    cmd.stdin(Stdio::from(slave.try_clone()?))
        .stdout(Stdio::from(slave.try_clone()?))
        .stderr(Stdio::from(slave));
    unsafe {
        cmd.pre_exec(|| {
            // Darwin sys/ttycom.h: TIOCSCTTY = _IO('t', 97).
            #[cfg(target_os = "macos")]
            const SET_CTTY: libc::c_ulong = 0x20007461;
            #[cfg(not(target_os = "macos"))]
            const SET_CTTY: libc::c_ulong = libc::TIOCSCTTY;
            if libc::setsid() < 0 || libc::ioctl(0, SET_CTTY, 0) < 0 {
                return Err(io::Error::last_os_error());
            }
            Ok(())
        });
    }
    Ok((cmd.spawn()?, master, reader, writer))
}

impl Harness {
    pub fn stop(&self, expected: Option<u32>) {
        let mut active = self.0.lock().unwrap();
        if active
            .as_ref()
            .is_some_and(|s| expected.is_none() || expected == Some(s.id))
        {
            let mut session = active.take().unwrap();
            drop(active);
            super::terminate_child_tree(&mut session.child);
        }
    }
}

#[tauri::command]
pub fn harness_start(
    state: State<'_, Harness>,
    agent: String,
    cwd: String,
    prompt: String,
    cols: u16,
    rows: u16,
    output: Channel<Update>,
) -> Result<u32, String> {
    let cmd = interactive(&agent, Path::new(&cwd), &prompt)?;
    let shared = state.inner().clone();
    let mut active = shared.0.lock().unwrap();
    if active.is_some() {
        return Err("请先结束当前 CLI 会话".into());
    }
    let (child, master, mut reader, mut writer) =
        spawn_terminal(cmd, cols, rows).map_err(|e| format!("启动 CLI 失败：{e}"))?;
    let id = NEXT_ID.fetch_add(1, Ordering::Relaxed);
    let (input, rx) = mpsc::sync_channel::<String>(256);
    *active = Some(Session {
        id,
        child,
        master,
        input,
    });
    drop(active);
    let errors = output.clone();
    thread::spawn(move || {
        for data in rx {
            if let Err(e) = writer.write_all(data.as_bytes()) {
                let _ = errors.send(Update::Error {
                    message: e.to_string(),
                });
                break;
            }
        }
    });
    let exited = Arc::new(AtomicBool::new(false));
    let reader_exited = exited.clone();
    let owner = shared.clone();
    let read = thread::spawn(move || {
        let mut buf = [0u8; 8192];
        let mut drain_deadline: Option<Instant> = None;
        loop {
            if drain_deadline.is_none() && reader_exited.load(Ordering::Acquire) {
                drain_deadline = Some(Instant::now() + Duration::from_millis(200));
            }
            if drain_deadline.is_some_and(|d| Instant::now() >= d) {
                break;
            }
            let timeout_ms = drain_deadline.map_or(100, |d| {
                d.saturating_duration_since(Instant::now())
                    .as_millis()
                    .clamp(1, 50) as libc::c_int
            });
            let mut fd = libc::pollfd {
                fd: reader.as_raw_fd(),
                events: libc::POLLIN,
                revents: 0,
            };
            let ready = unsafe { libc::poll(&mut fd, 1, timeout_ms) };
            if ready < 0 {
                if io::Error::last_os_error().kind() == io::ErrorKind::Interrupted {
                    continue;
                }
                break;
            }
            if ready == 0 {
                if drain_deadline.is_some() {
                    break;
                }
                continue;
            }
            if fd.revents & libc::POLLIN != 0 {
                match reader.read(&mut buf) {
                    Ok(0) => break,
                    Ok(n) => {
                        if output
                            .send(Update::Data {
                                bytes: buf[..n].to_vec(),
                            })
                            .is_err()
                        {
                            owner.stop(Some(id));
                            break;
                        }
                    }
                    Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                    Err(_) => break,
                }
            } else if fd.revents & (libc::POLLHUP | libc::POLLERR | libc::POLLNVAL) != 0 {
                break;
            }
        }
        output
    });
    thread::spawn(move || {
        let code = loop {
            thread::sleep(Duration::from_millis(80));
            let mut slot = shared.0.lock().unwrap();
            let Some(session) = slot.as_mut().filter(|s| s.id == id) else {
                break None;
            };
            if let Ok(Some(status)) = session.child.try_wait() {
                slot.take();
                break status.code();
            }
        };
        exited.store(true, Ordering::Release);
        if let Ok(output) = read.join() {
            let _ = output.send(Update::Exit { code });
        }
    });
    Ok(id)
}

#[tauri::command]
pub fn harness_input(state: State<'_, Harness>, id: u32, data: String) -> Result<(), String> {
    let slot = state.0.lock().unwrap();
    let session = slot.as_ref().filter(|s| s.id == id).ok_or("对话已结束")?;
    session
        .input
        .try_send(data)
        .map_err(|_| "终端未接收输入，请重试".into())
}

#[tauri::command]
pub fn harness_resize(state: State<'_, Harness>, id: u32, cols: u16, rows: u16) {
    let slot = state.0.lock().unwrap();
    if let Some(s) = slot.as_ref().filter(|s| s.id == id) {
        unsafe {
            libc::ioctl(s.master.as_raw_fd(), libc::TIOCSWINSZ, &size(cols, rows));
        }
    }
}

#[tauri::command]
pub async fn harness_stop(state: State<'_, Harness>, id: u32) -> Result<(), String> {
    let shared = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || shared.stop(Some(id)))
        .await
        .map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_invalid_inputs_and_arbitrary_executables() {
        let cwd = env::current_dir().unwrap();
        assert!(interactive("sh", &cwd, "test").is_err());
        assert!(interactive("codex", Path::new("."), "hello").is_err());
        assert!(interactive("pi", &cwd, "a\x1bb").is_err());
        assert!(interactive("agy", &cwd, &"x".repeat(100_000)).is_err());
    }

    #[test]
    fn uses_native_interactive_flags_without_shell_expansion() {
        let dir = env::temp_dir().join(format!("amh-harness-{}", std::process::id()));
        std::fs::create_dir(&dir).unwrap();
        let prompt = "历史资料\n$(echo test) ' \" $HOME ; & --print";
        for agent in AGENTS {
            std::os::unix::fs::symlink("/bin/echo", dir.join(agent)).unwrap();
            let cmd = command_for(agent, &dir, prompt, vec![dir.clone()]).unwrap();
            assert_eq!(cmd.get_current_dir(), Some(dir.as_path()));
            assert_eq!(
                cmd.get_args().collect::<Vec<_>>(),
                vec![
                    if agent == "agy" {
                        "--prompt-interactive"
                    } else {
                        "--"
                    },
                    prompt
                ]
            );
            std::fs::remove_file(dir.join(agent)).unwrap();
        }
        std::fs::remove_dir(dir).unwrap();
    }

    #[test]
    fn interactive_pty_supports_input_output_and_controlling_terminal() {
        let mut command = Command::new("/bin/sh");
        command.args(["-c", "test -t 0 && test -t 1 && test -t 2 || exit 2; stty size; read -r reply; printf 'received:%s' \"$reply\" > /dev/tty"]);
        let (mut child, _master, mut reader, mut writer) = spawn_terminal(command, 90, 33).unwrap();
        writer.write_all("你好 CLI\n".as_bytes()).unwrap();
        let mut output = Vec::new();
        let mut buf = [0; 512];
        let deadline = std::time::Instant::now() + Duration::from_secs(5);
        while std::time::Instant::now() < deadline {
            let mut fd = libc::pollfd {
                fd: reader.as_raw_fd(),
                events: libc::POLLIN,
                revents: 0,
            };
            if unsafe { libc::poll(&mut fd, 1, 100) } <= 0 {
                continue;
            }
            match reader.read(&mut buf) {
                Ok(0) | Err(_) => break,
                Ok(n) => output.extend_from_slice(&buf[..n]),
            }
        }
        if child.try_wait().unwrap().is_none() && std::time::Instant::now() >= deadline {
            let _ = child.kill();
        }
        let text = String::from_utf8_lossy(&output);
        assert!(child.wait().unwrap().success(), "{text}");
        assert!(
            text.contains("33 90") && text.contains("received:你好 CLI"),
            "{text}"
        );
    }
}
