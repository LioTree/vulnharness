import contextlib
import io
import subprocess
import unittest
from unittest import mock

from vulnharness.docker import ENTRY, Docker
from vulnharness.util import Error

RESET = (
    "\x1b[?1049l"
    "\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1004l\x1b[?1006l\x1b[?1015l"
    "\x1b[?2004l\x1b[?2031l"
    "\x1b[?25h\x1b[?7h\x1b[0m"
    "\x1b[<u\x1b[<u\x1b[>4;0m"
    "\x1b]7501;state=clear\x1b\\"
)


class AttachTest(unittest.TestCase):
    def attach(self, returncode, tty):
        completed = subprocess.CompletedProcess(["docker"], returncode)
        stdout = io.StringIO()
        with mock.patch("vulnharness.docker.subprocess.run", return_value=completed) as run, \
             mock.patch("vulnharness.docker.sys.stdin.isatty", return_value=tty), \
             mock.patch("vulnharness.docker.termios.tcgetattr", return_value=["saved"]), \
             mock.patch("vulnharness.docker.termios.tcsetattr") as restore, \
             contextlib.redirect_stdout(stdout):
            code = Docker().attach("container")
        return code, run.call_args.args[0], restore, stdout.getvalue()

    def test_attach_runs_the_entry_attach_command(self):
        code, command, restore, output = self.attach(0, tty=True)
        self.assertEqual(code, 0)
        self.assertEqual(command, ["docker", "exec", "-i", "-t", "container", ENTRY, "attach"])
        restore.assert_called_once_with(mock.ANY, mock.ANY, ["saved"])
        self.assertEqual(output, RESET)

    def test_attach_without_a_host_tty_does_not_allocate_one(self):
        _, command, restore, _ = self.attach(0, tty=False)
        self.assertEqual(command, ["docker", "exec", "-i", "container", ENTRY, "attach"])
        restore.assert_not_called()

    def test_nonzero_exit_is_an_error(self):
        with self.assertRaisesRegex(Error, r"Cannot attach to container \(7\)"):
            self.attach(7, tty=True)


if __name__ == "__main__":
    unittest.main()
