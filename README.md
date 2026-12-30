# Nicotine+ Prometheus Exporter

A Nicotine+ plugin that serves Prometheus metrics. Tested with Nicotine+ 3.3.11. 100% vibe coded.

## Install

Copy the folder [`prometheus_exporter`](prometheus_exporter) into your Nicotine+ plugins folder:

- Linux: `~/.local/share/nicotine/plugins/`
- Windows: `%AppData%\nicotine\plugins\`

Then enable **Prometheus Exporter** in *Preferences → Plugins*.

## Settings

| Setting | Default | Notes |
|---|---|---|
| `host` | `127.0.0.1` | Bind address. Use `0.0.0.0` to allow remote scrapes. |
| `port` | `9469` | |
| `scrape_timeout` | `5` | Seconds to wait for the Nicotine+ main thread. |
| `detail_level` | `Default` | See [Detail levels](#detail-levels). Applies from the next scrape. |

Disable and re-enable the plugin after changing `host` or `port`.

## Endpoints

- `/metrics`: Prometheus text format
- `/health`: returns `ok`

## Metrics

| Metric | Labels | Description |
|---|---|---|
| `nicotine_info` | `version`, `username` | Always 1 |
| `nicotine_connected` | | 1 if logged in |
| `nicotine_login_status` | | 0=offline, 1=away, 2=online |
| `nicotine_connections` | | Open network connections |
| `nicotine_transfer_rate_bytes_per_second` | `direction` | Current total upload/download rate |
| `nicotine_{downloaded,uploaded}_bytes_total` | `scope` | `session` (since start) or `total` (since statistics reset) |
| `nicotine_{started,completed}_{downloads,uploads}_total` | `scope` | Transfer counts |
| `nicotine_statistics_since_timestamp_seconds` | `scope` | Start time of the scope |
| `nicotine_transfers` | `direction`, `status` | Transfers in the list by status |
| `nicotine_peer_speed_bytes_per_second` | peer labels | Summed speed of active transfers |
| `nicotine_peer_active_transfers` | peer labels | |
| `nicotine_peer_queued_files` | peer labels | |
| `nicotine_peer_queued_bytes` | peer labels | Size of queued files |
| `nicotine_peer_remaining_bytes` | peer labels | Bytes left for active and queued files |
| `nicotine_shared_files` / `nicotine_shared_folders` | | Counts sent to the server (respects the "reveal buddy/trusted shares" settings) |
| `nicotine_shares_rescanning` | | 1 while shares are being rescanned |
| `nicotine_profile_upload_speed_bytes_per_second` | | Upload speed the server reports for your profile |
| `nicotine_upload_slots_free` | | 1 if a new upload would start right away |
| `nicotine_upload_slots_total` | | Upload slots advertised to peers |
| `nicotine_upload_slots_limit_enabled` | | 1 if uploads are limited by slot count rather than bandwidth |
| `nicotine_upload_queue_size` | | Queued uploads |
| `nicotine_upload_active_users` / `nicotine_upload_queued_users` | | |
| `nicotine_exporter_collector_success` | `section` | 0 if part of the collection failed |
| `nicotine_exporter_collector_duration_seconds` | `section` | Time spent collecting each section |
| `nicotine_exporter_collect_duration_seconds` | | Time spent collecting all metrics |
| `nicotine_exporter_detail_level` | | Configured detail level (0, 1 or 2) |

Peer labels are `direction`, `user`, `ip`, `port` and `country`.
Peer series only exist while a peer has active or queued transfers.
Nicotine+ only knows the IP address and country of peers it is watching, so
these labels can be empty. If a peer's IP address changes, a new series starts.

### Detail levels

The `detail_level` setting adds per-file metrics. They are off by default
because every file creates its own series.

| Level | Adds |
|---|---|
| `Default` | Nothing: only the metrics above |
| `Active files` | Per-file metrics for files currently transferring |
| `Active and queued files` | The same, plus every queued file |

| Metric | Labels | Description |
|---|---|---|
| `nicotine_transfer_file_size_bytes` | file labels | File size |
| `nicotine_transfer_file_transferred_bytes` | file labels | Bytes already transferred |
| `nicotine_transfer_file_progress_ratio` | file labels | Progress from 0 to 1 |

File labels are `direction`, `user`, `status` and `file`. Join with the peer metrics on `direction` and `user` to get the peer's
IP address and country. When a queued file starts transferring, its `status`
label changes, so a new series starts.

## Prometheus config

```yaml
scrape_configs:
  - job_name: nicotine
    static_configs:
      - targets: ["127.0.0.1:9469"]
```

## Grafana dashboard

Import [`grafana/nicotine-plus.json`](grafana/nicotine-plus.json) into Grafana.

![Grafana dashboard](grafana/grafana.png)
