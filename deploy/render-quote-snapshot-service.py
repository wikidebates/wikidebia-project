"""Render a literal systemd command without secrets or shell expansion."""
from pathlib import Path
import runpy
import sys

quote = runpy.run_path(str(Path(__file__).with_name("render-service.py")))["quote"]


def render(repo, campaign, docroot):
    if not all(Path(p).is_absolute() for p in (repo, campaign, docroot)):
        raise ValueError("Absolute paths required")
    argv = [campaign + "/venv/bin/python", "-B", repo + "/kit/scripts/wikidebia_quote_receipt_snapshot.py",
            "publish", "--project-root", repo, "--resolver-root", campaign + "/resolver",
            "--state", campaign + "/state", "--key-file", campaign + "/quote-receipts.key",
            "--docroot", docroot]
    command = " ".join(quote(p, exec_argument=True) for p in argv)
    return ("[Unit]\nDescription=Refresh encrypted Wikidebia receipt snapshot\n"
            "[Service]\nType=oneshot\nUMask=0077\nTimeoutStartSec=180\nExecStart=" + command + "\n")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit("Usage: render-quote-snapshot-service.py REPO CAMPAIGN DOCUMENTROOT")
    print(render(*sys.argv[1:]), end="")
