"""Metric collection and Prometheus text exposition rendering.

Kept free of pynicotine imports so it can be unit tested without Nicotine+.
"""

import math
import time

DETAIL_DEFAULT = 0
DETAIL_ACTIVE_FILES = 1
DETAIL_ALL_FILES = 2
DETAIL_LEVEL_NAMES = ("Default", "Active files", "Active and queued files")

# Mirrors pynicotine.transfers.TransferStatus
STATUS_TRANSFERRING = "Transferring"
STATUS_QUEUED = "Queued"
STATUS_GETTING_STATUS = "Getting status"
QUEUED_STATUSES = {STATUS_QUEUED, STATUS_GETTING_STATUS}

# Mirrors pynicotine.slskmessages.UserStatus.OFFLINE
USER_STATUS_OFFLINE = 0

STAT_COUNTERS = (
    ("downloaded_size", "nicotine_downloaded_bytes_total", "Bytes downloaded"),
    ("uploaded_size", "nicotine_uploaded_bytes_total", "Bytes uploaded"),
    ("started_downloads", "nicotine_started_downloads_total", "Downloads started"),
    ("completed_downloads", "nicotine_completed_downloads_total", "Downloads completed"),
    ("started_uploads", "nicotine_started_uploads_total", "Uploads started"),
    ("completed_uploads", "nicotine_completed_uploads_total", "Uploads completed"),
)


class MetricFamily:
    __slots__ = ("name", "metric_type", "help_text", "samples")

    def __init__(self, name, metric_type, help_text):
        self.name = name
        self.metric_type = metric_type
        self.help_text = help_text
        self.samples = []

    def add(self, value, **labels):
        if value is not None:
            self.samples.append((labels, value))


class _Registry:

    def __init__(self):
        self.families = {}

    def _family(self, name, metric_type, help_text):
        family = self.families.get(name)
        if family is None:
            family = self.families[name] = MetricFamily(name, metric_type, help_text)
        return family

    def gauge(self, name, help_text):
        return self._family(name, "gauge", help_text)

    def counter(self, name, help_text):
        return self._family(name, "counter", help_text)


def _collect_info(reg, core, version):
    users = core.users
    login_status = getattr(users, "login_status", USER_STATUS_OFFLINE)

    reg.gauge("nicotine_info", "Nicotine+ instance information").add(
        1, version=version or "", username=getattr(users, "login_username", None) or "")
    reg.gauge("nicotine_connected", "Whether logged in to the Soulseek server").add(
        int(login_status != USER_STATUS_OFFLINE))
    reg.gauge("nicotine_login_status", "Login status (0=offline, 1=away, 2=online)").add(
        int(login_status))


def _collect_bandwidth(reg, core):
    rate = reg.gauge("nicotine_transfer_rate_bytes_per_second", "Current total transfer rate")
    rate.add(core.uploads.total_bandwidth, direction="upload")
    rate.add(core.downloads.total_bandwidth, direction="download")


def _collect_statistics(reg, core, config):
    session_stats = (getattr(core.statistics, "session_stats", None) if core.statistics else None) or {}
    total_stats = config.sections.get("statistics", {})

    for scope, stats in (("session", session_stats), ("total", total_stats)):
        for stat_id, name, help_text in STAT_COUNTERS:
            reg.counter(name, f"{help_text} (scope: session since start, total since reset)").add(
                stats.get(stat_id), scope=scope)

        since = stats.get("since_timestamp")
        if since:
            reg.gauge("nicotine_statistics_since_timestamp_seconds",
                      "Unix time the statistics scope started").add(since, scope=scope)


def _collect_transfers(reg, core, detail_level=DETAIL_DEFAULT):
    by_status = reg.gauge("nicotine_transfers", "Number of transfers by status")
    speed = reg.gauge("nicotine_peer_speed_bytes_per_second",
                      "Summed speed of active transfers with a peer")
    active = reg.gauge("nicotine_peer_active_transfers", "Active transfers with a peer")
    queued = reg.gauge("nicotine_peer_queued_files", "Queued files with a peer")
    queued_bytes = reg.gauge("nicotine_peer_queued_bytes", "Total size of queued files with a peer")
    remaining = reg.gauge("nicotine_peer_remaining_bytes",
                          "Bytes left to transfer for active and queued files with a peer")

    if detail_level > DETAIL_DEFAULT:
        file_size = reg.gauge("nicotine_transfer_file_size_bytes", "Size of a transferring or queued file")
        file_done = reg.gauge("nicotine_transfer_file_transferred_bytes",
                              "Bytes already transferred of a transferring or queued file")
        file_progress = reg.gauge("nicotine_transfer_file_progress_ratio",
                                  "Progress of a transferring or queued file (0-1)")

    addresses = getattr(core.users, "addresses", None) or {}
    countries = getattr(core.users, "countries", None) or {}

    for direction, manager in (("upload", core.uploads), ("download", core.downloads)):
        status_counts = {}
        # username -> [speed, active, queued, queued_bytes, remaining_bytes]
        peers = {}

        for transfer in list(manager.transfers.values()):
            status = transfer.status or "Unknown"
            status_counts[status] = status_counts.get(status, 0) + 1

            is_active = status == STATUS_TRANSFERRING
            if not is_active and status not in QUEUED_STATUSES:
                continue

            peer = peers.setdefault(transfer.username or "", [0, 0, 0, 0, 0])
            size = transfer.size or 0
            offset = transfer.current_byte_offset or 0
            peer[4] += max(0, size - offset)

            if detail_level >= (DETAIL_ACTIVE_FILES if is_active else DETAIL_ALL_FILES):
                file_labels = {"direction": direction, "user": transfer.username or "", "status": status,
                               "file": getattr(transfer, "virtual_path", None) or ""}
                file_size.add(size, **file_labels)
                file_done.add(offset, **file_labels)
                file_progress.add(min(offset / size, 1) if size > 0 else 0, **file_labels)

            if is_active:
                peer[0] += transfer.speed or 0
                peer[1] += 1
            else:
                peer[2] += 1
                peer[3] += size

        for status, count in sorted(status_counts.items()):
            by_status.add(count, direction=direction, status=status)

        for username, values in sorted(peers.items()):
            ip_address, port = addresses.get(username) or ("", "")
            labels = {
                "direction": direction,
                "user": username,
                "ip": ip_address or "",
                "port": str(port) if port else "",
                "country": countries.get(username) or "",
            }
            for family, value in zip((speed, active, queued, queued_bytes, remaining), values):
                family.add(value, **labels)


def _collect_shares(reg, core, config):
    shares = core.shares
    rescanning = bool(getattr(shares, "rescanning", False))
    reg.gauge("nicotine_shares_rescanning", "Whether shares are being rescanned").add(int(rescanning))

    if rescanning:
        return

    share_dbs = shares.share_dbs
    transfers_cfg = config.sections.get("transfers", {})
    groups = ["public"]

    # Same visibility rules as Shares.send_num_shared_folders_files()
    if transfers_cfg.get("reveal_buddy_shares"):
        groups.append("buddy")
    if transfers_cfg.get("reveal_trusted_shares"):
        groups.append("trusted")

    files = sum(len(share_dbs.get(f"{group}_files", {})) for group in groups)
    folders = sum(len(share_dbs.get(f"{group}_streams", {})) for group in groups)

    reg.gauge("nicotine_shared_files", "Shared files advertised to the server").add(files)
    reg.gauge("nicotine_shared_folders", "Shared folders advertised to the server").add(folders)


def _collect_upload_profile(reg, core, config):
    uploads = core.uploads
    transfers_cfg = config.sections.get("transfers", {})

    reg.gauge("nicotine_profile_upload_speed_bytes_per_second",
              "Average upload speed reported by the server for own profile").add(uploads.upload_speed)
    reg.gauge("nicotine_upload_slots_free", "Whether a new upload would start immediately").add(
        int(bool(uploads.is_new_upload_accepted())))
    reg.gauge("nicotine_upload_slots_total", "Total upload slots advertised to peers").add(
        uploads.get_total_uploads_allowed())
    reg.gauge("nicotine_upload_slots_limit_enabled", "Whether uploads are limited by slot count").add(
        int(bool(transfers_cfg.get("useupslots"))))
    reg.gauge("nicotine_upload_queue_size", "Queued uploads").add(len(uploads.queued_transfers))
    reg.gauge("nicotine_upload_active_users", "Users with active uploads").add(len(uploads.active_users))
    reg.gauge("nicotine_upload_queued_users", "Users with queued uploads").add(len(uploads.queued_users))


def parse_detail_level(value):
    """Accepts a level number or one of DETAIL_LEVEL_NAMES (as stored by the dropdown setting)."""

    if isinstance(value, str):
        names = [name.lower() for name in DETAIL_LEVEL_NAMES]
        if value.strip().lower() in names:
            return names.index(value.strip().lower())
    try:
        return min(max(int(value), DETAIL_DEFAULT), DETAIL_ALL_FILES)
    except (TypeError, ValueError):
        return DETAIL_DEFAULT


def collect(core, config, version=None, total_conns=None, detail_level=DETAIL_DEFAULT):
    """Collect all metrics. Returns (families, errors); a failing section is
    reported via nicotine_exporter_collector_success instead of failing the scrape."""

    start = time.perf_counter()
    reg = _Registry()
    success = reg.gauge("nicotine_exporter_collector_success", "Whether a collector section succeeded")
    duration = reg.gauge("nicotine_exporter_collector_duration_seconds",
                         "Time spent collecting a collector section")

    sections = (
        ("info", lambda: _collect_info(reg, core, version)),
        ("bandwidth", lambda: _collect_bandwidth(reg, core)),
        ("statistics", lambda: _collect_statistics(reg, core, config)),
        ("transfers", lambda: _collect_transfers(reg, core, detail_level)),
        ("shares", lambda: _collect_shares(reg, core, config)),
        ("upload_profile", lambda: _collect_upload_profile(reg, core, config)),
    )

    errors = []

    for section, func in sections:
        section_start = time.perf_counter()
        try:
            func()
            success.add(1, section=section)
        except Exception as error:  # pylint: disable=broad-except
            success.add(0, section=section)
            errors.append((section, error))
        duration.add(time.perf_counter() - section_start, section=section)

    reg.gauge("nicotine_connections", "Open network connections").add(total_conns)
    reg.gauge("nicotine_exporter_detail_level",
              "Configured collector detail level (0=default, 1=active files, 2=active and queued files)"
              ).add(detail_level)
    reg.gauge("nicotine_exporter_collect_duration_seconds", "Total time spent collecting all metrics").add(
        time.perf_counter() - start)

    return list(reg.families.values()), errors


def _escape_label_value(value):
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _format_value(value):
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, int):
        return str(value)

    value = float(value)
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    if value.is_integer():
        return str(int(value))
    return repr(value)


def render(families):
    lines = []

    for family in families:
        if not family.samples:
            continue

        help_text = family.help_text.replace("\\", "\\\\").replace("\n", "\\n")
        lines.append(f"# HELP {family.name} {help_text}")
        lines.append(f"# TYPE {family.name} {family.metric_type}")

        for labels, value in family.samples:
            if labels:
                label_str = ",".join(f'{key}="{_escape_label_value(val)}"' for key, val in labels.items())
                lines.append(f"{family.name}{{{label_str}}} {_format_value(value)}")
            else:
                lines.append(f"{family.name} {_format_value(value)}")

    return "\n".join(lines) + "\n"
