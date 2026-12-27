"""Render the suspended course archive jobs from a local platform checkout."""
import argparse
from pathlib import Path
import re
import subprocess
import sys

DIRECTORY = Path(__file__).resolve().parent
PLATFORM_COMMIT = "58d01f35676753dff80b7bfa208c66bbcce5c944"
IMAGE_REF = re.compile(r"[a-z0-9][a-z0-9./:_-]*@sha256:[a-f0-9]{64}")
DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
KUBE_NAME = re.compile(rf"{DNS_LABEL}(?:\.{DNS_LABEL})*")


def load_transport(platform_checkout):
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-C", str(platform_checkout), "show", "--no-ext-diff", "--no-textconv",
         f"{PLATFORM_COMMIT}:backup/drive_transport.py"],
        stderr=subprocess.DEVNULL,
    ).decode()


def render(args):
    jobs = (DIRECTORY / "packages.yaml").read_text(encoding="utf-8")
    for token, value, count in (
        ("__API_IMAGE__", args.api_image, 2), ("__DRIVE_IMAGE__", args.drive_image, 1),
        ("__API_CONFIG_MAP__", args.api_config_map, 1), ("__API_WORKDIR__", args.api_workdir, 4),
        ("__EXCHANGE_NODE__", args.exchange_node, 2),
    ):
        if jobs.count(token) != count:
            raise ValueError("invalid_template")
        jobs = jobs.replace(token, value)
    for job, enabled in (("app", args.enable_app), ("drive", args.enable_drive)):
        marker = f"suspend: true # package-{job}-suspend"
        if jobs.count(marker) != 1:
            raise ValueError("invalid_template")
        jobs = jobs.replace(marker, "suspend: false" if enabled else "suspend: true")
    program = (DIRECTORY / "package_drive.py").read_text(encoding="utf-8")
    common = load_transport(args.platform_checkout)
    config_map = [
        "---",
        "apiVersion: v1",
        "kind: ConfigMap",
        "metadata:",
        "  name: learnhouse-package-drive-program",
        "  namespace: plane",
        "  annotations:",
        f'    learnhouse.imagepit/platform-commit: "{PLATFORM_COMMIT}"',
        "data:",
    ]
    for name, source in (("package_drive.py", program), ("drive_transport.py", common)):
        if not source.endswith("\n"):
            raise ValueError("invalid_program")
        config_map.append(f"  {name}: |")
        config_map.extend(f"    {line}" if line else "" for line in source.splitlines())
    return jobs + "\n".join(config_map) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--platform-checkout", type=Path, required=True)
    parser.add_argument("--api-image", required=True, help="API image pinned by SHA-256 digest")
    parser.add_argument("--drive-image", required=True, help="Image with Python 3, sh, cat and CA certificates, pinned by digest")
    parser.add_argument("--api-config-map", required=True)
    parser.add_argument("--api-workdir", choices=("/app/api", "/app"), default="/app/api")
    parser.add_argument("--exchange-node", required=True, help="Node hosting the API content and package exchange")
    parser.add_argument("--enable-app", action="store_true")
    parser.add_argument("--enable-drive", action="store_true")
    args = parser.parse_args(argv)
    if not IMAGE_REF.fullmatch(args.api_image) or not IMAGE_REF.fullmatch(args.drive_image):
        parser.error("both image references must be pinned by SHA-256 digest")
    if any(len(name) > limit or not KUBE_NAME.fullmatch(name)
           for name, limit in ((args.api_config_map, 253), (args.exchange_node, 63))):
        parser.error("invalid Kubernetes name")
    try:
        rendered = render(args)
    except (OSError, ValueError, subprocess.CalledProcessError):
        print("Unable to render packages from the supplied template and pinned platform commit.", file=sys.stderr)
        return 2
    sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    sys.exit(main())
