"""Daily logical backups for the independent Guangzhou and Shenzhen Q&A databases."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
from datetime import datetime, timedelta, timezone
import tempfile
from zoneinfo import ZoneInfo


ROOT = Path("/opt/zhineng-qa")
DAILY = ROOT / "backups/daily"
GIB = 1024**3
CHUNK = 8 * 1024**2
LOCAL = ZoneInfo("Asia/Shanghai")
FILE = re.compile(r"intelligent_qa_(\d{8}T\d{6}Z)\.dump")
HOSTS = {
    "production": ("VM-0-9-ubuntu", ["bash", str(ROOT / "app/scripts/server/tencent_qa.sh")], GIB),
    "test": ("VM-0-16-ubuntu", ["/usr/local/sbin/zhineng-qa"], 5 * GIB),
}
RESTORE_CHECK = ["pg_restore", "--exit-on-error", "--file=/dev/null"]


class CapacityError(RuntimeError):
    pass


def run(command, **kwargs):
    return subprocess.run(command, check=True, **kwargs)


def dump_time(path):
    match = FILE.fullmatch(path.name)
    return datetime.strptime(match[1], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def inventory(directory):
    return sorted((path for path in directory.iterdir()
                   if FILE.fullmatch(path.name) and path.is_file() and not path.is_symlink()),
                  key=dump_time, reverse=True)


def record_path(dump):
    return dump.with_suffix(".json")


def disk_status(directory, dumps, reserve):
    space = shutil.disk_usage(directory)
    latest = max((dump.stat().st_size for dump in dumps[:2]), default=0)
    # Recent sizes estimate the dump. The writer checks actual free space so
    # this estimate never determines the hard reserve.
    estimate = latest + max(latest // 20, 128 * 1024**2) if latest else 0
    usage = round(100 * space.used / (space.used + space.free), 1)
    return {"free_bytes": space.free, "disk_usage_percent": usage, "reserve_bytes": reserve,
            "estimated_dump_bytes": estimate, "days_on_disk": len({dump_time(p).astimezone(LOCAL).date() for p in dumps}),
            "latest": dumps[0].name if dumps else None,
            "capacity_warning": "critical" if usage >= 85 else "warning" if usage >= 75 else None}


def emit(event, **data):
    print(json.dumps({"event": event, **data}, ensure_ascii=False, sort_keys=True), flush=True)


def require_capacity(status):
    if status["free_bytes"] < status["estimated_dump_bytes"] + status["reserve_bytes"]:
        raise CapacityError("The daily volume lacks space for the next dump and its reserve")


def check_host(environment):
    host, helper, reserve = HOSTS[environment]
    if socket.gethostname() != host:
        raise RuntimeError("The backup target is not the configured Q&A host")
    if environment == "test":
        check = "/usr/local/sbin/zhineng-qa-storage-check"
        run([check, "runtime"])
        run([check, "backup", str(DAILY)])
    if DAILY.resolve() != DAILY or not DAILY.is_dir():
        raise RuntimeError("The daily backup directory is missing or has been redirected")
    if environment == "test" and DAILY.stat().st_dev == ROOT.stat().st_dev:
        # Protect the existing ten-GiB upload reserve on a shared physical filesystem.
        reserve = 10 * GIB
    return helper, reserve


def atomic_record(target, payload):
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".backup-record-", delete=False) as staged:
        scratch = Path(staged.name)
        try:
            staged.write((json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n").encode())
            staged.flush()
            os.fsync(staged.fileno())
            os.replace(scratch, target)
        finally:
            scratch.unlink(missing_ok=True)


def copy_with_reserve(stream, destination, directory, reserve):
    sha = hashlib.sha256()
    size = 0
    for piece in iter(lambda: stream.read(CHUNK), b""):
        if shutil.disk_usage(directory).free < reserve + len(piece):
            raise CapacityError("Stopped before the next write would consume the disk reserve")
        destination.write(piece)
        sha.update(piece)
        size += len(piece)
    return size, sha.hexdigest()


def collect_metadata(helper):
    command = helper + ["exec", "-T", "db", "sh", "-ec"]
    query = """SELECT json_build_object('postgresql', current_setting('server_version'),
        'extensions', (SELECT json_object_agg(extname, extversion) FROM pg_extension))"""
    versions = run(command + ['exec psql -XqAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"',
                               "sh", query], capture_output=True, text=True, timeout=30)
    image = run(["docker", "inspect", "--format", "{{.Config.Image}}", "zhineng-qa-api"],
                capture_output=True, text=True, timeout=15).stdout.strip()
    return {**json.loads(versions.stdout), "observed_api_image": image}


def validate_dump(helper, dump):
    with dump.open("rb", buffering=0) as handle:
        if handle.read(5) != b"PGDMP":
            raise RuntimeError("Unexpected archive format")
        handle.seek(0)
        run(helper + ["exec", "-T", "db", *RESTORE_CHECK], stdin=handle, stdout=subprocess.DEVNULL)


def digest_file(path):
    with path.open("rb") as stream:
        sha = hashlib.sha256()
        for piece in iter(lambda: stream.read(CHUNK), b""):
            sha.update(piece)
        return sha.hexdigest()


def manifest(environment, helper, dump, size, digest):
    date = dump_time(dump)
    return {"environment": environment, "file": dump.name, "bytes": size, "sha256": digest,
            "dump_started_utc": date.isoformat(), "business_date": str(date.astimezone(LOCAL).date()),
            "verified_utc": datetime.now(timezone.utc).isoformat(),
            "validation": "pg_restore archive decoded to /dev/null without database writes",
            **collect_metadata(helper)}


def create_dump(environment, helper, reserve, directory, now):
    dest = directory / f"intelligent_qa_{now:%Y%m%dT%H%M%SZ}.dump"
    if dest.exists() or dest.is_symlink():
        raise RuntimeError("A backup with this timestamp already exists")
    command = helper + ["exec", "-T", "db", "sh", "-ec",
                        'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc --no-owner --no-acl']
    with tempfile.NamedTemporaryFile(dir=directory, prefix=".dump-", suffix=".part", delete=False) as staged:
        part = Path(staged.name)
        try:
            with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
                try:
                    size, sha = copy_with_reserve(process.stdout, staged, directory, reserve)
                except BaseException:
                    process.kill()
                    raise
                if process.wait():
                    raise RuntimeError("pg_dump failed")
            staged.flush()
            os.fsync(staged.fileno())
            validate_dump(helper, part)
            details = manifest(environment, helper, dest, size, sha)
            os.replace(part, dest)
            atomic_record(record_path(dest), details)
            return details
        finally:
            part.unlink(missing_ok=True)


def rotate_legacy_retention(directory, now):
    dumps = inventory(directory)
    today = now.astimezone(LOCAL).date()
    required = {today - timedelta(days=i) for i in range(14)}
    observed = {dump_time(path).astimezone(LOCAL).date() for path in dumps}
    if not required <= observed:
        emit("retention_held_for_missing_days", days=sorted(map(str, required - observed)))
        return
    # Preserve the prior 15-day age threshold. Archives, checkpoint copies
    # and pending files have different names and are left intact.
    for path in dumps:
        if now.timestamp() - path.stat().st_mtime >= timedelta(days=15).total_seconds():
            path.unlink()
            record_path(path).unlink(missing_ok=True)


def check_today(environment, directory, dumps):
    today = datetime.now(LOCAL).date()
    newest = [path for path in dumps if dump_time(path).astimezone(LOCAL).date() == today]
    for path in newest:
        try:
            info = json.loads(record_path(path).read_text())
        except (OSError, ValueError):
            continue
        if info.get("environment") == environment and info.get("file") == path.name and info.get("bytes") == path.stat().st_size:
            emit("daily_backup_receipt_present", directory=str(directory), file=path.name)
            return
    raise RuntimeError("Today's verified local backup receipt is missing")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("environment", choices=HOSTS)
    parser.add_argument("mode", choices=("preflight", "run", "verify-latest", "check-today"))
    args = parser.parse_args()
    os.umask(0o077)
    helper, reserve = check_host(args.environment)
    dumps = inventory(DAILY)
    status = disk_status(DAILY, dumps, reserve)
    emit("backup_disk_status", environment=args.environment, **status)
    if args.mode == "preflight":
        require_capacity(status)
        return
    if args.mode == "check-today":
        check_today(args.environment, DAILY, dumps)
        return
    with (DAILY / ".backup.lock").open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            emit("backup_lock_held", environment=args.environment)
            return
        if args.mode == "verify-latest":
            newest = inventory(DAILY)[0]
            validate_dump(helper, newest)
            details = manifest(args.environment, helper, newest, newest.stat().st_size, digest_file(newest))
            if record_path(newest).exists():
                prior = json.loads(record_path(newest).read_text())
                if details["sha256"] != prior["sha256"] or details["bytes"] != prior["bytes"]:
                    raise RuntimeError("The archive disagrees with its initial verification record")
                details = prior
            else:
                atomic_record(record_path(newest), details)
        else:
            require_capacity(disk_status(DAILY, inventory(DAILY), reserve))
            details = create_dump(args.environment, helper, reserve, DAILY, datetime.now(timezone.utc))
            rotate_legacy_retention(DAILY, datetime.now(timezone.utc))
        emit("local_backup_verified", **details)


if __name__ == "__main__":
    try:
        main()
    except CapacityError as error:
        emit("backup_capacity_blocked", message=str(error))
        raise SystemExit(73) from None
    except (OSError, RuntimeError, ValueError, IndexError, subprocess.SubprocessError) as error:
        emit("backup_failed", failure=type(error).__name__, message=str(error))
        raise SystemExit(1) from None
