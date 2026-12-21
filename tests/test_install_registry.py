"""P-7: the Apps & Features version follows an in-app update."""

import winreg

from portablefix import install_registry


def _registry(entries):
    writes = []

    def read(root, key):
        if (root, key) not in entries:
            raise FileNotFoundError(key)
        return entries[(root, key)]

    def write(root, key, version):
        writes.append((root, key, version))

    return read, write, writes


def test_updates_only_the_entry_of_this_install(tmp_path):
    key = install_registry.UNINSTALL_KEY
    read, write, writes = _registry({
        (winreg.HKEY_CURRENT_USER, key): (str(tmp_path) + "\\", "1.21.0"),  # Inno adds the trailing "\"
        (winreg.HKEY_LOCAL_MACHINE, key): (str(tmp_path / "other"), "1.21.0"),
    })
    assert install_registry.sync_display_version(tmp_path, "1.22.0", read=read, write=write) == 1
    assert writes == [(winreg.HKEY_CURRENT_USER, key, "1.22.0")]


def test_current_version_missing_key_and_refused_write_are_no_ops(tmp_path):
    key = install_registry.UNINSTALL_KEY
    read, write, writes = _registry({(winreg.HKEY_CURRENT_USER, key): (str(tmp_path), "1.22.0")})
    assert install_registry.sync_display_version(tmp_path, "1.22.0", read=read, write=write) == 0
    assert writes == []

    def refused(root, key, version):
        raise PermissionError("not elevated")

    read, _, _ = _registry({(winreg.HKEY_LOCAL_MACHINE, key): (str(tmp_path), "1.0.0")})
    assert install_registry.sync_display_version(tmp_path, "1.22.0", read=read, write=refused) == 0


def test_the_clients_hive_is_checked_when_elevated_over_the_shoulder(tmp_path):
    sid = "S-1-5-21-1-2-3-1001"
    read, write, writes = _registry({
        (winreg.HKEY_USERS, f"{sid}\\{install_registry.UNINSTALL_KEY}"): (str(tmp_path), "1.0.0"),
    })
    assert install_registry.sync_display_version(tmp_path, "1.22.0", sid, read=read, write=write) == 1
    assert writes[0][0] == winreg.HKEY_USERS
