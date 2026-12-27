"""Windows asking the app to close so an installer can replace files."""

import ctypes
import sys

_WM_QUERYENDSESSION = 0x0011
_ENDSESSION_CLOSEAPP = 0x1


def is_restart_manager_query(event_type, message) -> bool:
    """For a QWidget.nativeEvent: is this Restart Manager's "may I close you?".

    A real shutdown or sign-out lacks ENDSESSION_CLOSEAPP and is left alone -
    the catalog's own actions that restart Windows must still get through.
    Qt answers yes by itself and never calls closeEvent for this question.
    """
    if sys.platform != "win32" or bytes(event_type) != b"windows_generic_MSG":
        return False
    from ctypes import wintypes

    msg = wintypes.MSG.from_address(int(message))
    return msg.message == _WM_QUERYENDSESSION and bool(msg.lParam & _ENDSESSION_CLOSEAPP)
