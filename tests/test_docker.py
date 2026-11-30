import contextlib
import io
import subprocess
import unittest
from unittest import mock

from vulnharness.docker import Docker


class AttachTest(unittest.TestCase):
    def attach(self, returncode, stderr):
        completed = subprocess.CompletedProcess(["docker"], returncode, "", stderr)
        stdout = io.StringIO()
        with mock.patch("vulnharness.docker.subprocess.run", return_value=completed) as run, \
             mock.patch("vulnharness.docker.sys.stdin.isatty", return_value=False), \
             contextlib.redirect_stdout(stdout):
            code = Docker().attach("container")
        return code, run.call_args.args[0], stdout.getvalue()

    def test_detach_escape_sequence_is_a_normal_exit(self):
        code, _, output = self.attach(1, "read escape sequence")
        self.assertEqual(code, 1)
        self.assertEqual(
            output,
            "\x1b[?1049l"
            "\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1004l\x1b[?1006l\x1b[?1015l"
            "\x1b[?2004l\x1b[?2031l"
            "\x1b[?25h\x1b[?7h\x1b[0m"
            "\x1b[<u\x1b[<u\x1b[>4;0m"
            "\x1b]7501;state=clear\x1b\\",
        )


if __name__ == "__main__":
    unittest.main()
