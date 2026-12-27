"""Prepare the kiosk's offline copy of the public school directory on the build Mac."""
import argparse
import json
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path
from urllib.request import build_opener, HTTPRedirectHandler

ORIGIN = "https://www.skischool.club"
PHOTO = re.compile(r"/images/instructors/[0-9]{4}/[A-Za-z0-9._-]{1,140}\.jpg")
CONTACT = re.compile(r"@|(?:\d[ ()+.-]*){7}|https?:|www\.|t\.me/|vk\.com|телефон|тел\.|whats?app", re.I)


class Directory(HTMLParser):
    def __init__(self):
        super().__init__()
        self.profiles = []
        self.current = None
        self.depth = 0
        self.field = None
        self.link = False
        self.unavailable = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = attrs.get("class", "").split()
        if tag == "div" and "Instructor" in classes and "InstructorVisible" in classes:
            if self.current is not None:
                raise ValueError("Unexpected nested instructor card")
            if attrs.get("unavailable") != "0":
                self.unavailable += 1
                return
            self.depth = 1
            self.current = {
                "name": "", "description": "", "image": "",
                "senior": "InstructorTop" in classes,
                "sports": [label for key, label in (("ski", "Горные лыжи"), ("snb", "Сноуборд"))
                           if attrs.get(key) not in (None, "", "0")],
                "kids": attrs.get("kids") == "1",
            }
            return
        if self.current is None:
            return
        if tag == "div":
            self.depth += 1
            if "InstructorName" in classes:
                self.field = "name"
            if "InstructorDataDesc" in classes:
                self.field = "description"
        if tag == "img" and PHOTO.fullmatch(attrs.get("src", "")):
            self.current["image"] = attrs["src"]
        if tag == "a":
            self.link = True
        if self.field and tag in ("span", "br", "p"):
            self.current[self.field] += " " if tag == "span" else "\n"

    def handle_data(self, data):
        if self.current is not None and self.field and not self.link:
            self.current[self.field] += data

    def handle_endtag(self, tag):
        if tag == "a":
            self.link = False
        if tag != "div" or self.current is None:
            return
        self.field = None
        self.depth -= 1
        if self.depth:
            return
        item = self.current
        self.current = None
        item["name"] = " ".join(item["name"].split())
        lines = (" ".join(line.split()) for line in item["description"].splitlines())
        item["description"] = "\n".join(line for line in lines if line and not CONTACT.search(line))
        if (not item["image"] or not item["sports"] or not 1 <= len(item["name"]) <= 64
                or CONTACT.search(item["name"]) or len(item["description"]) > 4000):
            raise ValueError("Unexpected public profile format")
        self.profiles.append(item)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def download(path, mime, limit):
    for attempt in range(3):
        try:
            with build_opener(NoRedirect).open(ORIGIN + path, timeout=16) as response:
                if response.headers.get_content_type() != mime:
                    raise ValueError("Unexpected content type")
                data = response.read(limit + 1)
                if not data or len(data) > limit:
                    raise ValueError("Resource outside size limit")
                return data
        except OSError:
            if attempt == 2:
                raise
            time.sleep(attempt + 1)


def build(output):
    page = download("/instructors/", "text/html", 2_000_000).decode("utf-8")
    if "Горнолыжная школа Крыловых" not in page:
        raise ValueError("Unexpected school")
    parser = Directory()
    parser.feed(page)
    parser.close()
    records = parser.profiles
    if parser.current or not 1 <= len(records) <= 200 or len({p["image"] for p in records}) != len(records):
        raise ValueError("Check the directory structure or duplicate photos")
    if output.exists():
        raise FileExistsError("Use an empty destination path for a new snapshot")
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        dest = Path(temp) / "team"
        dest.mkdir()

        def save_photo(pair):
            index, item = pair
            image = download(item.pop("image"), "image/jpeg", 2_000_000)
            if not image.startswith(b"\xff\xd8\xff"):
                raise ValueError("Invalid JPEG")
            (dest / f"{index}.jpg").write_bytes(image)

        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(save_photo, enumerate(records)))
        (dest / "profiles.json").write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
        dest.rename(output)
    print(f"Prepared {len(records)} profiles, skipped {parser.unavailable} unavailable")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, default=Path(__file__).resolve().parent / "team")
    build(cli.parse_args().output)
