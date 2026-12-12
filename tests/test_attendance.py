import json
from pathlib import Path
import subprocess
import sys
import threading
import unittest

from service.errors import ServiceError
from tests.test_operator import OperatorSetup


class AttendanceSetup(OperatorSetup):
    def open(self, east=100, west=100, at=10):
        return self.invoke('open-attendance-session',
                           {'session': 'town-hall', 'east': east, 'west': west, 'at': at})

    def sign(self, slip, hall='east', arrived=True, at=50):
        return self.invoke('ingest-attendance-signback',
                           {'session': 'town-hall', 'hall': hall, 'slip': slip,
                            'arrived': arrived, 'at': at})

    def sign_many(self, hall, count, arrived, at=50, prefix=None):
        for index in range(count):
            self.sign(f'{prefix or hall}-{index}', hall=hall, arrived=index < arrived, at=at)

    def board(self, cutoff=100):
        return self.invoke('take-arrival-board', {'session': 'town-hall', 'cutoff': cutoff})

    def read_board(self, **data):
        return self.invoke('read-arrival-board', {'session': 'town-hall', **data})


class SessionTests(AttendanceSetup, unittest.TestCase):
    def setUp(self):
        self.start()

    def test_reopen_with_same_figures_is_a_noop(self):
        first = self.open(east=100, west=200, at=10)
        self.assertTrue(first['opened'])
        again = self.open(east=100, west=200, at=10)
        self.assertEqual((again['opened'], again['generation']), (False, 1))

    def test_reopen_with_changed_figures_conflicts(self):
        self.open(east=100, west=200)
        with self.assertRaises(ServiceError) as raised:
            self.open(east=101, west=200)
        self.assertEqual(raised.exception.code, 'session_changed')

    def test_unknown_session_reports_404(self):
        with self.assertRaises(ServiceError) as raised:
            self.board()
        self.assertEqual(raised.exception.status, 404)
        with self.assertRaises(ServiceError) as raised:
            self.read_board()
        self.assertEqual(raised.exception.status, 404)

    def test_read_without_any_board_reports_404(self):
        self.open()
        with self.assertRaises(ServiceError) as raised:
            self.read_board()
        self.assertEqual(raised.exception.code, 'board_missing')

    def test_signback_before_opening_is_rejected(self):
        self.open(at=10)
        with self.assertRaises(ServiceError) as raised:
            self.sign('early-1', at=5)
        self.assertEqual(raised.exception.code, 'signback_before_open')


class SignbackTests(AttendanceSetup, unittest.TestCase):
    def setUp(self):
        self.start()
        self.open(east=10, west=10)

    def test_retried_signback_is_counted_once(self):
        self.assertTrue(self.sign('e-1')['recorded'])
        retry = self.sign('e-1')
        self.assertEqual((retry['recorded'], retry['reused']), (False, True))
        board = self.board()
        self.assertEqual(board['halls']['east']['responses'], 1)

    def test_changed_signback_content_conflicts(self):
        self.sign('e-1', arrived=True)
        with self.assertRaises(ServiceError) as raised:
            self.sign('e-1', arrived=False)
        self.assertEqual(raised.exception.code, 'signback_clash')

    def test_non_responders_are_not_counted_as_unread(self):
        self.sign_many('east', 5, 4)
        self.sign_many('west', 5, 2)
        board = self.board()
        # Four of five east slips arrived; the other five seated people never
        # answered and stay outside the fraction instead of counting as absent.
        self.assertEqual(board['halls']['east']['rate'], 0.8)
        self.assertEqual(board['halls']['west']['rate'], 0.4)


class BoardMathTests(AttendanceSetup, unittest.TestCase):
    def setUp(self):
        self.start()

    def test_overall_rate_weighs_actual_attendance_not_response_volume(self):
        self.open(east=100, west=900)
        self.sign_many('east', 50, 50)
        self.sign_many('west', 90, 9)
        board = self.board()
        self.assertEqual(board['halls']['east']['rate'], 1.0)
        self.assertEqual(board['halls']['west']['rate'], 0.1)
        # Pooling the slips would give 59/140 and let the busier hall dominate;
        # the board weighs each hall by the people actually present: 190/1000.
        self.assertEqual(board['overall']['rate'], 0.19)
        self.assertNotEqual(board['overall']['rate'], round(59 / 140, 5))

    def test_overall_rate_combines_both_halls_populations(self):
        self.open(east=1000, west=100)
        self.sign_many('east', 100, 80)
        self.sign_many('west', 10, 5)
        board = self.board()
        self.assertEqual(board['overall']['rate'], round(850 / 1100, 5))
        self.assertEqual(board['overall']['attendance'], 1100)

    def test_ten_percent_threshold_is_a_hard_boundary(self):
        self.open(east=500, west=10)
        self.sign_many('west', 5, 5)
        self.sign_many('east', 49, 49)
        thin = self.board(cutoff=100)
        self.assertEqual(thin['halls']['east']['sufficient'], False)
        self.assertEqual((thin['conclusion'], thin['publishable']), ('provisional', True))
        self.assertEqual(thin['insufficient'], ['east'])
        self.sign('east-49', at=150)
        full = self.board(cutoff=200)
        self.assertEqual(full['halls']['east']['sufficient'], True)
        self.assertEqual((full['conclusion'], full['publishable']), ('final', True))
        self.assertEqual(full['insufficient'], [])

    def test_both_halls_thin_withholds_publication(self):
        self.open(east=1000, west=500)
        self.sign_many('east', 10, 10)
        self.sign_many('west', 5, 5)
        board = self.board()
        self.assertEqual((board['conclusion'], board['publishable']), ('withhold', False))
        self.assertEqual(board['insufficient'], ['east', 'west'])

    def test_hall_without_any_signback_blanks_the_session_rate(self):
        self.open(east=100, west=100)
        self.sign_many('east', 50, 40)
        board = self.board()
        self.assertIsNone(board['halls']['west']['rate'])
        self.assertIsNone(board['overall']['rate'])
        self.assertEqual((board['conclusion'], board['publishable']), ('provisional', True))
        self.assertEqual(board['insufficient'], ['west'])


class BoardVersionTests(AttendanceSetup, unittest.TestCase):
    def setUp(self):
        self.start()
        self.open(east=10, west=20, at=10)
        self.sign_many('east', 5, 5)
        self.sign_many('west', 5, 5)

    def test_board_is_frozen_and_late_signback_enters_the_next_board(self):
        first = self.board(cutoff=100)
        self.assertEqual((first['version'], first['created']), (1, True))
        self.sign('east-late', arrived=False, at=90)
        again = self.board(cutoff=100)
        self.assertEqual((again['version'], again['created']), (1, False))
        self.assertEqual(again['halls']['east']['responses'], 5)
        nxt = self.board(cutoff=200)
        self.assertEqual((nxt['version'], nxt['created']), (2, True))
        self.assertEqual(nxt['halls']['east']['responses'], 6)
        self.assertEqual(nxt['halls']['east']['rate'], round(5 / 6, 5))
        self.assertGreater(nxt['through_seq'], first['through_seq'])

    def test_cutoff_excludes_later_signbacks(self):
        self.sign('east-future', at=150)
        self.assertEqual(self.board(cutoff=100)['halls']['east']['responses'], 5)
        self.assertEqual(self.board(cutoff=200)['halls']['east']['responses'], 6)

    def test_read_paths_return_frozen_snapshots(self):
        first = self.board(cutoff=100)
        second = self.board(cutoff=200)
        self.assertEqual(self.read_board(), {k: v for k, v in second.items() if k != 'created'})
        self.assertEqual(self.read_board(version=1)['cutoff'], 100)
        self.assertEqual(self.read_board(cutoff=200)['version'], 2)
        self.assertEqual(self.read_board(version=1),
                         {k: v for k, v in first.items() if k != 'created'})
        with self.assertRaises(ServiceError) as raised:
            self.read_board(version=1, cutoff=100)
        self.assertEqual(raised.exception.status, 422)
        for query in ({'version': 9}, {'cutoff': 900}):
            with self.assertRaises(ServiceError) as raised:
                self.read_board(**query)
            self.assertEqual(raised.exception.code, 'board_missing')

    def test_concurrent_schedulers_share_one_board_version(self):
        barrier = threading.Barrier(2)
        results, failures = [], []

        def scheduler():
            try:
                barrier.wait(timeout=5)
                results.append(self.board(cutoff=100))
            except Exception as exc:  # noqa: BLE001 - collected for assertion
                failures.append(exc)

        threads = [threading.Thread(target=scheduler) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(failures, [])
        self.assertEqual([board['version'] for board in results], [1, 1])
        self.assertEqual(sum(board['created'] for board in results), 1)
        self.assertEqual(results[0]['overall'], results[1]['overall'])


class TerminalRotationTests(AttendanceSetup, unittest.TestCase):
    def setUp(self):
        self.start()
        self.open(east=10, west=10, at=10)
        self.sign_many('east', 5, 5)
        self.sign_many('west', 5, 5)

    def rotate(self, expected, at=110):
        return self.invoke('rotate-attendance-terminal',
                           {'session': 'town-hall', 'expected_generation': expected, 'at': at})

    def test_new_generation_does_not_reuse_old_samples(self):
        old = self.board(cutoff=100)
        self.assertEqual((old['version'], old['generation']), (1, 1))
        self.assertEqual(self.rotate(1)['generation'], 2)
        fresh = self.board(cutoff=120)
        self.assertEqual((fresh['version'], fresh['generation']), (2, 2))
        self.assertEqual(fresh['overall']['responses'], 0)
        self.assertEqual(fresh['conclusion'], 'withhold')
        self.sign_many('east', 2, 1, prefix='east-new')
        self.sign_many('west', 2, 2, prefix='west-new')
        current = self.board(cutoff=130)
        self.assertEqual(current['generation'], 2)
        self.assertEqual(current['overall']['responses'], 4)
        self.assertEqual(current['conclusion'], 'final')

    def test_old_board_keeps_its_numbers_and_source_generation(self):
        self.board(cutoff=100)
        self.rotate(1)
        kept = self.read_board(version=1)
        self.assertEqual(kept['generation'], 1)
        self.assertEqual(kept['halls']['east']['responses'], 5)
        self.assertEqual(kept['overall']['rate'], 1.0)

    def test_stale_rotation_is_rejected(self):
        self.rotate(1)
        with self.assertRaises(ServiceError) as raised:
            self.rotate(1)
        self.assertEqual(raised.exception.code, 'stale_terminal')

    def test_signback_retry_after_rotation_keeps_original_generation(self):
        self.sign('e-mark', at=60)
        self.rotate(1)
        retry = self.sign('e-mark', at=60)
        self.assertEqual((retry['recorded'], retry['generation']), (False, 1))
        late = self.sign('e-new', at=120)
        self.assertEqual(late['generation'], 2)


class PerfBudgetTests(unittest.TestCase):
    def test_ten_thousand_signbacks_stay_within_latency_and_memory_budget(self):
        script = Path(__file__).with_name('attendance_perf.py')
        completed = subprocess.run([sys.executable, str(script)], check=True, timeout=300,
                                   capture_output=True, text=True)
        report = json.loads(completed.stdout.strip().splitlines()[-1])
        self.assertEqual(report['requests'], 40)
        self.assertLess(report['max_latency_ms'], 100)
        self.assertLess(report['peak_rss_kb'], 64 * 1024)


if __name__ == '__main__':
    unittest.main()
