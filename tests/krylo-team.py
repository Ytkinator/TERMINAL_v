"""Offline smoke tests for the directory importer and the kiosk's allowlist."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "krylo"))
from build_team import Directory
from server import team_assets

CARD = """
<div class="Instructor InstructorTop InstructorVisible" unavailable="0" ski="A" snb="0" kids="1">
 <img src="/placeholder.gif">
 <div class="InstructorData">
  <img src="/images/instructors/2026/.test.portrait-1.jpg">
  <div class="InstructorDataDesc">
   Уроки <nobr>на лыжах.</nobr><br>Тест +7 (000) 000-00-00<br>
   <a href="https://example.test/">Страница</a><br>test@example.test<br>Для детей.
  </div>
 </div>
 <div class="InstructorName"><span>Имя</span><span>Фамилия</span></div>
</div>"""


class DirectoryTest(unittest.TestCase):
    def test_public_projection(self):
        parser = Directory()
        parser.feed(CARD.replace('unavailable="0"', 'unavailable="1"') + CARD)
        parser.close()
        self.assertEqual(parser.unavailable, 1)
        self.assertEqual(parser.profiles, [dict(
            name="Имя Фамилия", kids=True, sports=["Горные лыжи"], senior=True,
            description="Уроки на лыжах.\nДля детей.", image="/images/instructors/2026/.test.portrait-1.jpg",
        )])

    def test_only_school_photos(self):
        for prefix in ("https://example.test/images/", "/images/../images/", "//example.test/images/"):
            with self.assertRaises(ValueError):
                Directory().feed(CARD.replace("/images/", prefix))

    def test_missing_incomplete_or_extra_fields_do_not_publish(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            parser = Directory()
            parser.feed(CARD)
            record = parser.profiles[0]
            record.pop("image")
            manifest = path / "profiles.json"
            self.assertEqual(team_assets(path)["/team.json"][1], b"[]")
            manifest.write_text(json.dumps([record]), encoding="utf-8")
            self.assertEqual(team_assets(path)["/team.json"][1], b"[]")
            (path / "0.jpg").write_bytes(b"\xff\xd8\xff")
            (path / "extra.jpg").write_bytes(b"\xff\xd8\xff")
            self.assertEqual(set(team_assets(path)), {"/team.json", "/team/0.jpg"})
            manifest.write_text(json.dumps([dict(record, other="ignored")]), encoding="utf-8")
            self.assertEqual(team_assets(path)["/team.json"][1], b"[]")


if __name__ == "__main__":
    unittest.main()
