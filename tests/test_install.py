import install


def fake(answers):
    return lambda *command: answers.get(" ".join(command[1:]), "")


def test_detect_lan(monkeypatch):
    wifi = {"-l": "lo0 en0 en5 utun3", "getifaddr en5": "192.168.7.20",
            "getoption en5 subnet_mask": "255.255.255.0"}
    # The default route belongs to a VPN and en0 is not connected.
    monkeypatch.setattr(install, "output", fake({**wifi, "-n get default": "  interface: utun3"}))
    assert install.detect_lan() == "192.168.7.20/24"
    both = {**wifi, "getifaddr en0": "10.0.0.2", "getoption en0 subnet_mask": "255.255.0.0"}
    monkeypatch.setattr(install, "output", fake({**both, "-n get default": "  interface: en5"}))
    assert install.detect_lan() == "192.168.7.20/24"
    monkeypatch.setattr(install, "output", fake({}))
    assert install.detect_lan() == ""


def test_hosts_from_env_file(tmp_path):
    path = tmp_path / ".env"
    assert install.env_hosts(path) == []
    path.write_text("# LIBRARY_HOSTS=no\nOTHER=1\nLIBRARY_HOSTS=\"one.example, two.example\"\n")
    assert install.env_hosts(path) == ["one.example", "two.example"]
    path.write_text("LIBRARY_HOSTS=\n")
    assert install.env_hosts(path) == []
