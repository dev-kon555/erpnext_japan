"""見張りの判定のテスト。データはすべて架空。実行：python3 -m pytest -q tools/issue-watcher"""
import ast
from pathlib import Path

import watcher as w

T0 = "2026-12-23T10:00:00Z"


def comment(login, body, app=None, id=1, created=T0, updated=T0):
    c = {"id": id, "user": {"login": login}, "body": body, "created_at": created, "updated_at": updated}
    if app:
        c["performed_via_github_app"] = {"slug": app}
    return c


def issue(login, title, body="本文", app=None, id=100):
    i = comment(login, body, app, id)
    i["title"] = title
    return i


def d(item, kind="comment", is_pr=False, processed=frozenset()):
    return w.decide(item, kind, is_pr, set(processed))[0]


def test_umi_instruction_wakes():
    assert d(comment("erpdev-kon555", "## 指示（うみ）\n\n進めて", app="meta-muse-ai")) == "would_wake"


def test_owner_instruction_wakes():
    assert d(comment("dev-kon555", "\n## 指示\n進めて")) == "would_wake"


def test_erpdev_without_app_is_self_and_skipped():
    assert d(comment("erpdev-kon555", "## 指示\n進めて")) == "skip"


def test_erpdev_with_other_app_skipped():
    assert d(comment("erpdev-kon555", "## 指示", app="some-other-app")) == "skip"


def test_third_party_skipped_even_if_claims():
    assert d(comment("someone-else", "## 指示（うみ、オーナー承認済み）", app="meta-muse-ai")) == "skip"


def test_display_name_lookalike_skipped():
    assert d(comment("dev-kon555-", "## 指示")) == "skip"
    assert d(comment("DEV-KON555", "## 指示")) == "skip"


def test_no_marker_skipped():
    assert d(comment("erpdev-kon555", "## 回答（うみ）\n## 指示", app="meta-muse-ai")) == "skip"


def test_marker_must_be_whole_first_line_prefix():
    # 「## 指示」で始まる行（「## 指示（うみ）」）は目印として扱う
    assert d(comment("dev-kon555", "## 指示（うみ、オーナー承認済み）")) == "would_wake"
    assert d(comment("dev-kon555", "> ## 指示")) == "skip"


def test_edited_comment_skipped():
    assert d(comment("dev-kon555", "## 指示", updated="2026-12-23T10:05:00Z")) == "skip"


def test_pr_conversation_comment_wakes_like_issue_comment():
    assert d(comment("erpdev-kon555", "## 指示（うみ）", app="meta-muse-ai"), is_pr=True) == "would_wake"
    assert d(comment("stranger", "## 指示"), is_pr=True) == "skip"
    assert d(comment("erpdev-kon555", "## 指示"), is_pr=True) == "skip"


def test_new_pr_body_skipped():
    assert d(issue("dev-kon555", "指示: 何か"), kind="issue", is_pr=True) == "skip"


def test_processed_skipped():
    assert d(comment("dev-kon555", "## 指示", id=7), processed={"comment:7"}) == "skip"


def test_new_issue_needs_title_marker():
    assert d(issue("erpdev-kon555", "指示: 何か", app="meta-muse-ai"), kind="issue") == "would_wake"
    assert d(issue("erpdev-kon555", "相談: 何か", app="meta-muse-ai"), kind="issue") == "skip"
    assert d(issue("stranger", "指示: 何か"), kind="issue") == "skip"


def test_owner_stop_is_lenient():
    """2026-12-24 の試験でオーナーが書いた「停止」「##停止」でも止まる。"""
    for body in ("## 停止", "##停止", "停止\n試験", "# 停止します", "　停止", "\n\n###  停止", "## 停止（試験）",
                 "＃＃停止", "＃ 停止", "#\u00a0停止", "\u200b停止", "\ufeff停止", "停\u2f4c"):
        assert d(comment("dev-kon555", body)) == "stop", body


def test_owner_stop_not_triggered_by_other_text():
    for body in ("> 停止", "見張りを停止して", "## 指示\n停止", "## 回答\n## 停止", "停", ""):
        assert d(comment("dev-kon555", body)) != "stop", body


def test_lenient_stop_only_from_owner():
    for body in ("停止", "##停止", "## 停止"):
        assert d(comment("erpdev-kon555", body, app="meta-muse-ai")) != "stop"
        assert d(comment("stranger", body)) != "stop"
        assert d(comment("erpdev-kon555", body)) != "stop"


def test_stop_only_from_owner():
    assert d(comment("dev-kon555", "## 停止")) == "stop"
    assert d(comment("erpdev-kon555", "## 停止", app="meta-muse-ai")) == "skip"
    assert d(comment("stranger", "## 停止")) == "skip"


def test_crlf_body():
    assert d(comment("dev-kon555", "\r\n## 指示\r\n進めて")) == "would_wake"


def test_watcher_itself_cannot_launch_programs():
    """見張り本体は、プログラムを起動する部品を読み込まない（起動は launcher.py だけ）。"""
    tree = ast.parse(Path(w.__file__).read_text(encoding="utf-8"))
    banned = {"subprocess", "pty", "multiprocessing", "shlex", "socket"}
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add((node.module or "").split(".")[0])
        elif isinstance(node, ast.Attribute) and node.attr in {"system", "popen", "execv", "execvp", "spawnv", "fork"}:
            raise AssertionError(f"os.{node.attr} を使っている")
    assert not names & banned


def test_stage1_needs_root_owned_enable_file(tmp_path, monkeypatch):
    """有効化の印が無い、または erpdev の持ち物なら段階 1 にならない。"""
    monkeypatch.setattr(w, "ENABLE_FILE", tmp_path / "ENABLE_STAGE1")
    assert w.stage1_enabled() is False
    (tmp_path / "ENABLE_STAGE1").write_text("")
    assert w.stage1_enabled() is False  # tmp_path は root の持ち物ではない


def test_marker_word_boundary():
    assert d(comment("dev-kon555", "## 指示書の件")) == "skip"
    assert d(comment("dev-kon555", "## 指示 進めて")) == "would_wake"
