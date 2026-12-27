"""Starting a program with the desktop user's rights (user_process)."""

import subprocess
import sys

import pytest

from portablefix import user_process
from portablefix.paths import system_tool

_SID = "S-1-5-21-1-2-3-1001"
_PROFILE = r"C:\Users\client"


class _FakeApi:
    def __init__(self, shell=11, token=22, elevated=False, sid=_SID, profile=_PROFILE, error=None):
        self.shell, self._token, self._elevated = shell, token, elevated
        self.sid, self.profile, self.error = sid, profile, error
        self.created, self.closed = [], []

    def open_shell(self):
        return self.shell

    def token(self, process):
        return self._token

    def elevated(self, token):
        return self._elevated

    def token_sid(self, token):
        return self.sid

    def process_sid(self):
        return _SID

    def profile_path(self, sid):
        return self.profile

    def create(self, parent, token, program, command_line, folder):
        if self.error:
            raise self.error
        self.created.append((parent, token, program, command_line))
        return 33, 4242

    def wait(self, handle, timeout):
        return True

    def exit_code(self, handle):
        return 7

    def close(self, handle):
        self.closed.append(handle)


def test_the_program_is_a_child_of_the_shell_below_the_users_profile():
    api = _FakeApi()
    process = user_process.start([r"AppData\winget.exe", "--id", 'a b" & calc'], api)
    [(parent, token, program, line)] = api.created
    assert (parent, token, program) == (11, 22, _PROFILE + r"\AppData\winget.exe")
    # One argument, quoted for CreateProcess: no shell ever reads it.
    assert line == subprocess.list2cmdline([program, "--id", 'a b" & calc'])
    assert (process.pid, process.wait(1), process.returncode) == (4242, 7, 7)
    assert api.closed == [22, 11]  # the process handle lives as long as the object
    del process
    assert api.closed == [22, 11, 33]


@pytest.mark.parametrize("broken", [
    {"shell": None},  # no Explorer
    {"token": None},
    {"elevated": True},  # UAC off: nothing lesser to start with
    {"elevated": None},
    {"sid": "S-1-5-21-9-9-9-1002"},  # over-the-shoulder elevation
    {"sid": None},
    {"profile": ""},  # never a path relative to the working directory
    {"error": OSError("refused")},
])
def test_nothing_is_started_when_it_cannot_be_done_safely(broken):
    api = _FakeApi(**broken)
    assert user_process.start([r"AppData\winget.exe"], api) is None
    assert api.created == []
    assert 33 not in api.closed


@pytest.mark.skipif(sys.platform != "win32", reason="real Windows process creation")
def test_a_real_child_of_explorer_reports_its_exit_code():
    # Skips where there is no ordinary Explorer (CI runners: UAC is off).
    process = user_process.start([system_tool("cmd"), "/c", "exit", "7"])
    if process is None:
        pytest.skip("no Explorer with ordinary rights for this account")
    assert process.wait(30) == 7
