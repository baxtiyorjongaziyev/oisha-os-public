from scripts.uptime_probe import FAIL_STREAK, build_message, collect_checks, run, step

ALL_UP = "oisha=active\nopenclaw-gateway=active\nhermes-gateway=active\n"


def test_collect_checks_all_up():
    checks = collect_checks("200", True, ALL_UP)
    assert all(checks.values())
    assert set(checks) == {"api", "server", "oisha", "openclaw-gateway", "hermes-gateway"}


def test_ssh_down_hides_service_checks():
    checks = collect_checks("000", False, "")
    assert checks == {"api": False, "server": False}


def test_inactive_service_detected():
    checks = collect_checks("200", True, ALL_UP.replace("hermes-gateway=active", "hermes-gateway=failed"))
    assert checks["hermes-gateway"] is False
    assert checks["oisha"] is True


def test_single_failure_does_not_alert():
    state, down, recovered = step({}, {"api": False})
    assert down == [] and recovered == []
    assert state["streaks"]["api"] == 1


def test_alert_once_after_streak_then_recover():
    state = {}
    for _ in range(FAIL_STREAK):
        state, down, _ = step(state, {"api": False})
    assert down == ["api"]
    state, down, _ = step(state, {"api": False})
    assert down == []  # takroriy xabar yo'q
    state, down, recovered = step(state, {"api": True})
    assert recovered == ["api"] and state["alerted"] == []


def test_build_message_mentions_bot_names():
    msg = build_message(["hermes-gateway"], ["openclaw-gateway"])
    assert "Amina" in msg and "Mr.Jon" in msg
    assert build_message([], []) == ""


def test_run_writes_state_and_output(tmp_path):
    out = tmp_path / "out.txt"
    env = {
        "HEALTH_CODE": "000",
        "SSH_OK": "false",
        "STATE_FILE": str(tmp_path / "s" / "state.json"),
        "GITHUB_OUTPUT": str(out),
    }
    assert run(env) == ""
    msg = run(env)
    assert "Hetzner server" in msg and "Oisha API" in msg
    assert "message<<UPTIME_EOF" in out.read_text(encoding="utf-8")


def test_state_out_keeps_old_state_until_committed(tmp_path):
    state = tmp_path / "state.json"
    nxt = tmp_path / "next.json"
    env = {"HEALTH_CODE": "000", "SSH_OK": "false", "STATE_FILE": str(state), "STATE_OUT": str(nxt)}
    run(env)
    assert nxt.exists() and not state.exists()
    nxt.replace(state)  # xabarsiz qadam: qabul qilindi
    first = run(env)  # 2-yiqilish: xabar
    assert "Hetzner server" in first and "toʻxtadi" in first
    # Telegram yetmadi -> next.json qabul qilinmaydi, keyingi run aynan shu xabarni beradi
    assert run(env) == first
