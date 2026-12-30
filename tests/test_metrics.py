import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "prometheus_exporter"))

import prometheus_metrics  # type: ignore[import-not-found]  # noqa: E402


def transfer(username, status, size=0, offset=0, speed=None, path=None):
    return SimpleNamespace(username=username, status=status, size=size,
                           current_byte_offset=offset, speed=speed, virtual_path=path)


class FakeUploads(SimpleNamespace):

    def is_new_upload_accepted(self):
        return self.accepting

    def get_total_uploads_allowed(self):
        return 3


def make_core(**overrides):
    uploads = FakeUploads(
        total_bandwidth=2048,
        upload_speed=500000,
        accepting=True,
        queued_transfers={"a": 1, "b": 2},
        active_users={"alice": {}},
        queued_users={"alice": {}, "bob": {}},
        transfers={
            1: transfer("alice", "Transferring", size=1000, offset=400, speed=1500.5, path="music\\a.flac"),
            2: transfer("alice", "Queued", size=300, path="music\\b.flac"),
            3: transfer("bob", "Getting status", size=50),
            4: transfer("carol", "Finished", size=10, offset=10),
        },
    )
    downloads = SimpleNamespace(
        total_bandwidth=4096,
        transfers={1: transfer("dave", "Transferring", size=100, offset=0, speed=100)},
    )
    core = SimpleNamespace(
        users=SimpleNamespace(
            login_status=2, login_username="me",
            addresses={"alice": ("1.2.3.4", 2234)}, countries={"alice": "DE"},
        ),
        uploads=uploads,
        downloads=downloads,
        statistics=SimpleNamespace(session_stats={"downloaded_size": 10, "completed_uploads": 1,
                                                  "since_timestamp": 1700000000}),
        shares=SimpleNamespace(rescanning=False, share_dbs={
            "public_files": {1: 0, 2: 0}, "public_streams": {1: 0},
            "buddy_files": {3: 0}, "buddy_streams": {2: 0},
            "trusted_files": {4: 0}, "trusted_streams": {3: 0},
        }),
    )
    for key, value in overrides.items():
        setattr(core, key, value)
    return core


def make_config(**transfers):
    return SimpleNamespace(sections={
        "statistics": {"downloaded_size": 999, "completed_uploads": 7, "since_timestamp": 1600000000},
        "transfers": {"useupslots": True, "reveal_buddy_shares": False, "reveal_trusted_shares": False,
                      **transfers},
    })


class CollectTest(unittest.TestCase):

    def scrape(self, core=None, config=None, **kwargs):
        families, errors = prometheus_metrics.collect(core or make_core(), config or make_config(),
                                                      version="3.3.11", **kwargs)
        return prometheus_metrics.render(families), errors

    def test_global_rates_and_statistics(self):
        text, errors = self.scrape(total_conns=12)

        self.assertEqual(errors, [])
        self.assertIn('nicotine_transfer_rate_bytes_per_second{direction="upload"} 2048', text)
        self.assertIn('nicotine_transfer_rate_bytes_per_second{direction="download"} 4096', text)
        self.assertIn('nicotine_downloaded_bytes_total{scope="session"} 10', text)
        self.assertIn('nicotine_downloaded_bytes_total{scope="total"} 999', text)
        self.assertIn('nicotine_completed_uploads_total{scope="total"} 7', text)
        self.assertIn('nicotine_connected 1', text)
        self.assertIn('nicotine_info{version="3.3.11",username="me"} 1', text)
        self.assertIn('nicotine_connections 12', text)
        self.assertIn("# TYPE nicotine_downloaded_bytes_total counter", text)

    def test_peer_metrics_with_address_and_country(self):
        text, _ = self.scrape()
        alice = 'direction="upload",user="alice",ip="1.2.3.4",port="2234",country="DE"'
        bob = 'direction="upload",user="bob",ip="",port="",country=""'

        self.assertIn(f"nicotine_peer_speed_bytes_per_second{{{alice}}} 1500.5", text)
        self.assertIn(f"nicotine_peer_active_transfers{{{alice}}} 1", text)
        self.assertIn(f"nicotine_peer_queued_files{{{alice}}} 1", text)
        self.assertIn(f"nicotine_peer_queued_bytes{{{alice}}} 300", text)
        self.assertIn(f"nicotine_peer_remaining_bytes{{{alice}}} 900", text)
        self.assertIn(f"nicotine_peer_queued_files{{{bob}}} 1", text)
        self.assertIn('user="dave"', text)
        # Finished transfers are counted by status but not exported as peers
        self.assertIn('nicotine_transfers{direction="upload",status="Finished"} 1', text)
        self.assertNotIn('user="carol"', text)

    def test_profile_and_shares(self):
        text, _ = self.scrape()

        self.assertIn("nicotine_shared_files 2\n", text)
        self.assertIn("nicotine_shared_folders 1\n", text)
        self.assertIn("nicotine_profile_upload_speed_bytes_per_second 500000", text)
        self.assertIn("nicotine_upload_slots_free 1", text)
        self.assertIn("nicotine_upload_slots_total 3", text)
        self.assertIn("nicotine_upload_queue_size 2", text)

        text, _ = self.scrape(config=make_config(reveal_buddy_shares=True, reveal_trusted_shares=True))
        self.assertIn("nicotine_shared_files 4\n", text)
        self.assertIn("nicotine_shared_folders 3\n", text)

    def test_shares_skipped_while_rescanning(self):
        core = make_core(shares=SimpleNamespace(rescanning=True, share_dbs={}))
        text, _ = self.scrape(core=core)

        self.assertIn("nicotine_shares_rescanning 1", text)
        self.assertNotIn("nicotine_shared_files", text)

    def test_failing_section_does_not_break_scrape(self):
        core = make_core(shares=None)
        text, errors = self.scrape(core=core)

        self.assertEqual([section for section, _ in errors], ["shares"])
        self.assertIn('nicotine_exporter_collector_success{section="shares"} 0', text)
        self.assertIn('nicotine_exporter_collector_success{section="transfers"} 1', text)
        self.assertIn("nicotine_upload_slots_total 3", text)

    def test_collection_durations(self):
        text, _ = self.scrape()

        self.assertIn('nicotine_exporter_collector_duration_seconds{section="transfers"} ', text)
        self.assertIn("nicotine_exporter_collect_duration_seconds ", text)

    def test_detail_levels(self):
        upload = 'direction="upload",user="alice"'
        active = f'{upload},status="Transferring",file="music\\\\a.flac"'
        queued = f'{upload},status="Queued",file="music\\\\b.flac"'

        text, _ = self.scrape()
        self.assertNotIn("nicotine_transfer_file_", text)
        self.assertIn("nicotine_exporter_detail_level 0", text)

        text, _ = self.scrape(detail_level=prometheus_metrics.parse_detail_level("Active files"))
        self.assertIn(f"nicotine_transfer_file_size_bytes{{{active}}} 1000", text)
        self.assertIn(f"nicotine_transfer_file_transferred_bytes{{{active}}} 400", text)
        self.assertIn(f"nicotine_transfer_file_progress_ratio{{{active}}} 0.4", text)
        self.assertNotIn(queued, text)

        text, _ = self.scrape(detail_level=prometheus_metrics.parse_detail_level("Active and queued files"))
        self.assertIn(f"nicotine_transfer_file_size_bytes{{{queued}}} 300", text)
        self.assertIn(f"nicotine_transfer_file_progress_ratio{{{queued}}} 0", text)
        self.assertIn('status="Getting status"', text)
        self.assertNotIn('user="carol"', text)
        family = prometheus_metrics.MetricFamily("m", "gauge", "h")
        family.add(1, user='a"b\\c\nd')

        self.assertIn('m{user="a\\"b\\\\c\\nd"} 1', prometheus_metrics.render([family]))


if __name__ == "__main__":
    unittest.main()
