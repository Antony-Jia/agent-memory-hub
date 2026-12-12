from adapters.codex.app_server import CodexAppServerClient


def test_iter_turns_follows_cursors():
    client = CodexAppServerClient.__new__(CodexAppServerClient)
    pages = {
        None: {"turns": [{"id": "t1"}], "nextCursor": "c1"},
        "c1": {"turns": [{"id": "t2"}], "nextCursor": None},
    }
    client.list_turns = lambda thread_id, cursor=None, limit=100: pages[cursor]
    assert list(client.iter_turns("thread-1")) == [{"id": "t1"}, {"id": "t2"}]


def test_readonly_surface_excludes_mutations():
    forbidden = {"archive_thread", "delete_thread", "revert_thread"}
    assert forbidden.isdisjoint(dir(CodexAppServerClient))


def test_iter_pages_supports_real_data_key():
    client = CodexAppServerClient.__new__(CodexAppServerClient)
    pages = {
        None: {"data": [{"id": "t1"}], "nextCursor": "c1"},
        "c1": {"data": [{"id": "t2"}], "nextCursor": None},
    }
    client.list_threads = lambda cursor=None, limit=100: pages[cursor]
    assert list(client.iter_threads()) == [{"id": "t1"}, {"id": "t2"}]
