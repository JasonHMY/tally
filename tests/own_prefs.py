"""A Mac keeps a program's preferences under the program's name (an app's under its bundle's identifier), with whoever
runs it: HOME does not move them. A test that builds one gives it a name of its own, and takes them away after."""

import os
import subprocess
from pathlib import Path
from uuid import uuid4


def own_name(add_cleanup):
    name = "tally-test-" + uuid4().hex
    add_cleanup(forget, name)
    return name


def forget(name):
    import pwd  # HOME is another folder while the tests run

    subprocess.run(["defaults", "delete", name], capture_output=True)  # says no where nothing was written
    (Path(pwd.getpwuid(os.getuid()).pw_dir) / "Library/Preferences" / (name + ".plist")).unlink(missing_ok=True)
