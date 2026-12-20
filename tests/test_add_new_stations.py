import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from openpyxl import Workbook, load_workbook

import add_new_stations


class AddNewStationsTests(unittest.TestCase):
    def test_adds_new_stations_without_changing_tracked_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "all_stations.xlsx"
            backup = Path(directory) / "all_stations_backup.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.append(["Station_id", "Station_name", "Coordinates", "Elevation", "Status"])
            sheet.append(["1", "Istniejaca", "[16, 53]", 100, "ACTIVE"])
            workbook.save(path)
            workbook.close()
            backup.write_bytes(b"existing backup")
            stations = {
                "1": {"name": "Istniejaca", "lon": 16, "lat": 53},
                "2": {"name": "Podgaje", "lon": 16.8406, "lat": 53.4817},
                "3": {"name": "Bez wspolrzednych", "lon": None, "lat": None},
            }

            with patch.object(add_new_stations, "EXCEL_FILE", str(path)), \
                    patch.object(add_new_stations, "fetch_imgw_stations", return_value=stations), \
                    patch("builtins.print"):
                add_new_stations.main(create_backup=False)
                add_new_stations.main(create_backup=False)

            workbook = load_workbook(path)
            rows = list(workbook.active.values)
            workbook.close()
            self.assertEqual(len(rows), 4)
            self.assertEqual(rows[2], ("2", "Podgaje", "[16.8406, 53.4817]", None, "ACTIVE"))
            self.assertEqual(rows[3][2], None)
            self.assertEqual(backup.read_bytes(), b"existing backup")

    def test_manual_update_still_creates_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "all_stations.xlsx"
            workbook = Workbook()
            workbook.active.append(["Station_id", "Station_name", "Coordinates", "Elevation", "Status"])
            workbook.active.append(["1", "Istniejaca", "[16, 53]", 100, "ACTIVE"])
            workbook.save(path)
            workbook.close()
            original = path.read_bytes()
            stations = {"2": {"name": "Nowa", "lon": 17, "lat": 52}}
            with patch.object(add_new_stations, "EXCEL_FILE", str(path)), \
                    patch.object(add_new_stations, "fetch_imgw_stations", return_value=stations), \
                    patch("builtins.print"):
                add_new_stations.main()
            self.assertEqual((Path(directory) / "all_stations_backup.xlsx").read_bytes(), original)

    def test_invalid_or_empty_station_response_fails(self):
        for payload in (None, {}, {"stations": []}, {"stations": {}}):
            with self.subTest(payload=payload):
                response = Mock()
                response.json.return_value = payload
                with patch.object(add_new_stations.requests, "get", return_value=response):
                    with self.assertRaises(ValueError):
                        add_new_stations.fetch_imgw_stations()


if __name__ == "__main__":
    unittest.main()
