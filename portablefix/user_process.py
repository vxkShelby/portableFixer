"""Start a program with the signed-in user's ordinary rights from the elevated app.

A process created with Explorer as its parent
(PROC_THREAD_ATTRIBUTE_PARENT_PROCESS) gets Explorer's token, not ours.

Qt-free and without a Windows import at module level, like target_user: the
Windows calls sit behind Win32Api, which tests replace with a fake.
"""

import ntpath
import os
import subprocess
import sys

from . import target_user
from .paths import system_tool


class UserProcess:
    """The part of Popen that ProcessCanceller and kill_process_tree use."""

    def __init__(self, api, handle, pid: int):
        self._api, self._handle, self.pid = api, handle, pid
        self.returncode: int | None = None

    def wait(self, timeout: float) -> int:
        if not self._api.wait(self._handle, timeout):
            raise subprocess.TimeoutExpired("user process", timeout)
        self.returncode = code = self._api.exit_code(self._handle)
        return code

    def kill(self) -> None:
        self._api.terminate(self._handle)

    def __del__(self):
        # Not earlier: another thread's cancel may still be killing through it.
        self._api.close(self._handle)


def start(args: list[str], api=None) -> UserProcess | None:
    """Runs args, hidden, as Explorer's child. args[0] is the program: a full
    path, or one below the user's profile folder. None, with nothing started,
    when that cannot be done with fewer rights than ours for the same account.

    Its output is not captured: handles are inherited from Explorer, not us."""
    if api is None and sys.platform != "win32":
        return None
    parent = token = None
    try:
        api = api or Win32Api()
        parent = api.open_shell()
        if not parent:
            return None
        token = api.token(parent)
        # An elevated Explorer (UAC off, built-in Administrator) has no lesser
        # rights to give, and a program the user can replace must not get ours.
        if not token or api.elevated(token) is not False:
            return None
        sid = api.token_sid(token)
        # Another account (over-the-shoulder elevation): what winget refused is
        # installed for the account we run as, not for the one at the desktop.
        if not sid or sid != api.process_sid():
            return None
        # The profile comes from HKLM (ProfileList), never from a variable.
        program = ntpath.join(api.profile_path(sid), args[0])
        if not ntpath.isabs(program):
            return None
        handle, pid = api.create(
            parent, token, program, subprocess.list2cmdline([program, *args[1:]]),
            os.path.dirname(system_tool("cmd")),
        )
        return UserProcess(api, handle, pid)
    except (OSError, AttributeError):
        return None
    finally:
        for handle in (token, parent):
            if api and handle:
                api.close(handle)


class Win32Api(target_user.Win32Api):
    PROCESS_CREATE_PROCESS = 0x0080
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    TOKEN_DUPLICATE = 0x0002
    TOKEN_ELEVATION_CLASS = 20  # TOKEN_INFORMATION_CLASS.TokenElevation
    PROC_THREAD_ATTRIBUTE_PARENT_PROCESS = 0x00020000
    CREATE_NEW_PROCESS_GROUP = 0x00000200
    CREATE_UNICODE_ENVIRONMENT = 0x00000400
    EXTENDED_STARTUPINFO_PRESENT = 0x00080000
    CREATE_NO_WINDOW = 0x08000000

    def __init__(self):
        super().__init__()
        ctypes, wt = self._ctypes, self._wt
        BOOL, DWORD, HANDLE, LPWSTR = wt.BOOL, wt.DWORD, wt.HANDLE, wt.LPWSTR
        void_p, size_t = ctypes.c_void_p, ctypes.c_size_t
        LPDWORD = ctypes.POINTER(DWORD)
        k32 = self._k32
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        userenv = ctypes.WinDLL("userenv", use_last_error=True)

        class STARTUPINFOW(ctypes.Structure):
            _fields_ = [
                ("cb", DWORD), ("lpReserved", LPWSTR), ("lpDesktop", LPWSTR), ("lpTitle", LPWSTR),
                ("dwX", DWORD), ("dwY", DWORD), ("dwXSize", DWORD), ("dwYSize", DWORD),
                ("dwXCountChars", DWORD), ("dwYCountChars", DWORD), ("dwFillAttribute", DWORD),
                ("dwFlags", DWORD), ("wShowWindow", wt.WORD), ("cbReserved2", wt.WORD),
                ("lpReserved2", void_p), ("hStdInput", HANDLE), ("hStdOutput", HANDLE), ("hStdError", HANDLE),
            ]

        class STARTUPINFOEXW(ctypes.Structure):
            _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", void_p)]

        class PROCESS_INFORMATION(ctypes.Structure):
            _fields_ = [("hProcess", HANDLE), ("hThread", HANDLE), ("dwProcessId", DWORD), ("dwThreadId", DWORD)]

        self._STARTUPINFOEXW, self._PROCESS_INFORMATION = STARTUPINFOEXW, PROCESS_INFORMATION

        def declare(function, restype, *argtypes):
            function.restype, function.argtypes = restype, list(argtypes)

        declare(user32.GetShellWindow, wt.HWND)
        declare(user32.GetWindowThreadProcessId, DWORD, wt.HWND, LPDWORD)
        declare(userenv.CreateEnvironmentBlock, BOOL, ctypes.POINTER(void_p), HANDLE, BOOL)
        declare(userenv.DestroyEnvironmentBlock, BOOL, void_p)
        declare(k32.OpenProcess, HANDLE, DWORD, BOOL, DWORD)
        declare(k32.InitializeProcThreadAttributeList, BOOL, void_p, DWORD, DWORD, ctypes.POINTER(size_t))
        declare(k32.UpdateProcThreadAttribute, BOOL, void_p, DWORD, size_t, void_p, size_t, void_p, void_p)
        declare(k32.DeleteProcThreadAttributeList, None, void_p)
        declare(
            k32.CreateProcessW, BOOL, wt.LPCWSTR, LPWSTR, void_p, void_p, BOOL, DWORD, void_p, wt.LPCWSTR,
            void_p, ctypes.POINTER(PROCESS_INFORMATION),
        )
        declare(k32.WaitForSingleObject, DWORD, HANDLE, DWORD)
        declare(k32.GetExitCodeProcess, BOOL, HANDLE, LPDWORD)
        declare(k32.TerminateProcess, BOOL, HANDLE, wt.UINT)
        self._user32, self._userenv = user32, userenv

    def _error(self) -> OSError:
        return self._ctypes.WinError(self._ctypes.get_last_error())

    def open_shell(self):
        """The Explorer that owns this desktop's shell window, or None."""
        pid = self._wt.DWORD(0)
        self._user32.GetWindowThreadProcessId(self._user32.GetShellWindow(), self._ctypes.byref(pid))
        if not pid.value:
            return None
        return self._k32.OpenProcess(
            self.PROCESS_CREATE_PROCESS | self.PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value,
        )

    def token(self, process):
        token = self._wt.HANDLE()
        if not self._adv.OpenProcessToken(
            process, self.TOKEN_QUERY | self.TOKEN_DUPLICATE, self._ctypes.byref(token),
        ):
            return None
        return token.value

    def elevated(self, token) -> bool | None:
        value, needed = self._wt.DWORD(0), self._wt.DWORD(0)
        if not self._adv.GetTokenInformation(
            token, self.TOKEN_ELEVATION_CLASS, self._ctypes.byref(value), self._ctypes.sizeof(value),
            self._ctypes.byref(needed),
        ):
            return None
        return bool(value.value)

    def create(self, parent, token, program: str, command_line: str, folder: str):
        """(process handle, pid) of a child of `parent` with the user's own
        environment; OSError when Windows refuses."""
        ctypes, wt = self._ctypes, self._wt
        size = ctypes.c_size_t(0)
        # The first call only reports the size.
        self._k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        attributes = ctypes.create_string_buffer(size.value)
        if not self._k32.InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size)):
            raise self._error()
        environment = ctypes.c_void_p()
        try:
            parent_handle = wt.HANDLE(parent)
            if not self._k32.UpdateProcThreadAttribute(
                attributes, 0, self.PROC_THREAD_ATTRIBUTE_PARENT_PROCESS, ctypes.byref(parent_handle),
                ctypes.sizeof(parent_handle), None, None,
            ):
                raise self._error()
            if not self._userenv.CreateEnvironmentBlock(ctypes.byref(environment), token, False):
                raise self._error()
            startup = self._STARTUPINFOEXW()
            startup.StartupInfo.cb = ctypes.sizeof(startup)
            startup.lpAttributeList = ctypes.cast(attributes, ctypes.c_void_p)
            info = self._PROCESS_INFORMATION()
            flags = (
                self.EXTENDED_STARTUPINFO_PRESENT | self.CREATE_UNICODE_ENVIRONMENT
                | self.CREATE_NO_WINDOW | self.CREATE_NEW_PROCESS_GROUP
            )
            if not self._k32.CreateProcessW(
                program, ctypes.create_unicode_buffer(command_line), None, None, False, flags, environment, folder,
                ctypes.byref(startup), ctypes.byref(info),
            ):
                raise self._error()
            self._k32.CloseHandle(info.hThread)
            return info.hProcess, int(info.dwProcessId)
        finally:
            if environment:
                self._userenv.DestroyEnvironmentBlock(environment)
            self._k32.DeleteProcThreadAttributeList(attributes)

    def wait(self, handle, timeout: float) -> bool:
        return self._k32.WaitForSingleObject(handle, int(timeout * 1000)) == 0  # WAIT_OBJECT_0

    def exit_code(self, handle) -> int:
        code = self._wt.DWORD(0)
        if not self._k32.GetExitCodeProcess(handle, self._ctypes.byref(code)):
            raise self._error()
        return code.value

    def terminate(self, handle) -> None:
        if not self._k32.TerminateProcess(handle, 1):
            raise self._error()

    def close(self, handle) -> None:
        self._k32.CloseHandle(handle)
