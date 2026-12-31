import os
import re
from datetime import datetime, timezone
from email.utils import format_datetime
import xml.etree.ElementTree as ET
from xml.dom import minidom

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

SOURCE_URL = "https://un.org"
FEED_URL = "https://github.io"
XML_FILE = "flux-1267-press-en.xml"


def parse_un_date(date_str: str) -> str:
    """Convertit une date ONU (ex: '29 December 2026') au format RFC 822."""
    try:
        dt = datetime.strptime(date_str.strip(), "%d %B %Y").replace(
            hour=12, minute=0, second=0, tzinfo=timezone.utc
        )
        return format_datetime(dt)
    except ValueError:
        return format_datetime(datetime.now(timezone.utc))


def build_press_url(symbol: str, date_str: str) -> str:
    """Construit l'URL officielle press.un.org à partir de la cote (ex: SC/16561)."""
    year_match = re.search(r"\b(20\d{2})\b", date_str)
    year = year_match.group(1) if year_match else str(datetime.now().year)
    clean_symbol = symbol.lower().replace("/", "").strip()
    return f"https://un.org{year}/{clean_symbol}.doc.htm"


def fetch_full_title(page, url: str, fallback_title: str) -> str:
    """Visite la page du communiqué si le titre est tronqué ('…') pour récupérer le titre complet."""
    if not fallback_title.endswith(("…", "...")):
        return fallback_title
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=20000)
        h1 = page.locator("h1").first
        if h1.count() > 0:
            full_text = h1.inner_text().strip()
            if full_text:
                return full_text
    except Exception:
        pass
    return fallback_title.rstrip("….").strip()


def format_title_and_desc(symbol: str, raw_title: str) -> tuple[str, str]:
    """Harmonise le titre et la description dans le style exact de votre flux."""
    cleaned = re.sub(
        r"^Security Council ISIL \(Da['’]esh\) and Al-Qaida Sanctions Committee\s+",
        "Sanctions Committee ",
        raw_title,
        flags=re.IGNORECASE,
    ).strip()

    if cleaned.startswith("Sanctions Committee ") and len(cleaned) > 20:
        cleaned = "Sanctions Committee " + cleaned[20].lower() + cleaned[21:]

    title = f"{symbol}: {cleaned}"
    description = (
        f"{symbol}. The ISIL (Da’esh) and Al-Qaida {cleaned}. "
        "See the press release for the affected entries."
    )
    return title, description


def fetch_latest_from_source() -> list[dict]:
    """Charge la page ONU avec un vrai navigateur headless pour lire le tableau JS."""
    items = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        )
        page = context.new_page()

        print(f"Connexion à la source : {SOURCE_URL}")
        page.goto(SOURCE_URL, wait_until="networkidle", timeout=60000)
        page.wait_for_selector("table tbody tr", timeout=30000)

        html = page.content()
        soup = BeautifulSoup(html, "html.parser")

        raw_rows = []
        for row in soup.select("table tbody tr"):
            cols = [td.get_text(" ", strip=True) for td in row.find_all("td")]
            if len(cols) < 3:
                continue

            symbol, date_str, raw_title = cols[0], cols[1], cols[2]
            if not symbol.startswith("SC/"):
                continue

            link_tag = row.find("a", href=True)
            if link_tag and link_tag["href"].startswith("http"):
                link = link_tag["href"]
            else:
                link = build_press_url(symbol, date_str)

            raw_rows.append((symbol, date_str, raw_title, link))

        # Récupération des titres complets pour les nouvelles entrées tronquées
        for symbol, date_str, raw_title, link in raw_rows:
            complete_title = fetch_full_title(page, link, raw_title)
            title, description = format_title_and_desc(symbol, complete_title)
            items.append(
                {
                    "guid": symbol,
                    "title": title,
                    "link": link,
                    "pubDate": parse_un_date(date_str),
                    "description": description,
                }
            )

        browser.close()
    return items


def update_xml_feed():
    if not os.path.exists(XML_FILE):
        raise FileNotFoundError(f"Fichier introuvable : {XML_FILE}")

    # Lecture en utf-8-sig pour éliminer tout BOM invisible
    with open(XML_FILE, "r", encoding="utf-8-sig") as f:
        xml_content = f.read().lstrip()

    ET.register_namespace("atom", "http://w3.org")
    root = ET.fromstring(xml_content)
    channel = root.find("channel")

    atom_link = channel.find("{http://w3.org}link")
    if atom_link is not None:
        atom_link.set("href", FEED_URL)

    # Liste des cotes déjà présentes dans le XML
    existing_guids = {
        item.findtext("guid").strip()
        for item in channel.findall("item")
        if item.findtext("guid")
    }

    fetched_items = fetch_latest_from_source()
    new_items = [it for it in fetched_items if it["guid"] not in existing_guids]

    if not new_items:
        print("Aucune nouveauté trouvée sur le site de l'ONU.")
        return

    # Insertion des nouveautés tout en haut (avant le premier <item> existant)
    channel_children = list(channel)
    first_item_index = next(
        (i for i, el in enumerate(channel_children) if el.tag == "item"),
        len(channel_children),
    )

    for offset, data in enumerate(new_items):
        item_el = ET.Element("item")
        ET.SubElement(item_el, "title").text = data["title"]
        ET.SubElement(item_el, "link").text = data["link"]

        guid_el = ET.SubElement(item_el, "guid", {"isPermaLink": "false"})
        guid_el.text = data["guid"]

        ET.SubElement(item_el, "pubDate").text = data["pubDate"]
        ET.SubElement(item_el, "description").text = data["description"]

        channel.insert(first_item_index + offset, item_el)

    last_build = channel.find("lastBuildDate")
    if last_build is not None:
        last_build.text = format_datetime(datetime.now(timezone.utc))

    # Écriture propre en UTF-8 pur sans BOM ni lignes vides superflues
    raw_bytes = ET.tostring(root, encoding="utf-8")
    dom = minidom.parseString(raw_bytes)
    pretty_lines = [
        line for line in dom.toprettyxml(indent="  ").splitlines() if line.strip()
    ]
    final_xml = "\n".join(pretty_lines) + "\n"

    with open(XML_FILE, "w", encoding="utf-8", newline="\n") as f:
        f.write(final_xml)

    print(f"Succès : {len(new_items)} nouveauté(s) ajoutée(s) dans {XML_FILE}.")


if __name__ == "__main__":
    update_xml_feed()
