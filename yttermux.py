#!/usr/bin/env python3

import json
import os
import random
import shutil
import subprocess
import sys
import time
from datetime import datetime
from urllib.parse import parse_qs, urlparse


RAW_URL = "PlaylistURL"

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
COOKIES_FILE = os.path.join(SCRIPT_DIR, "cookies.txt")
CACHE_FILE = os.path.join(SCRIPT_DIR, "playlist_cache.json")

CHUNK_SIZE = 50
MAX_EMPTY_CHUNKS = 2
SLEEP_BETWEEN_CHUNKS = 1.5
CACHE_THRESHOLD = 1

PLAYER_CLIENTS: list[str | None] = [
    None,
    "web_music,web",
    "tv",
    "mweb",
    "ios",
]
AUDIO_FORMAT_FALLBACK = "bestaudio/best"


def normalize_playlist_url(url: str) -> str:
    parsed = urlparse(url)
    if "music.youtube.com" in parsed.netloc:
        playlist_id = parse_qs(parsed.query).get("list", [None])[0]
        if playlist_id:
            return f"https://www.youtube.com/playlist?list={playlist_id}"
    return url


def normalize_video_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.netloc in ("youtu.be", "www.youtu.be"):
        video_id = parsed.path.lstrip("/")
        if video_id:
            return f"https://www.youtube.com/watch?v={video_id}"
    if "youtube.com" in parsed.netloc:
        video_id = parse_qs(parsed.query).get("v", [None])[0]
        if video_id:
            return f"https://www.youtube.com/watch?v={video_id}"
    return url


PLAYLIST_URL = normalize_playlist_url(RAW_URL)


def parse_print_output(stdout: str) -> list[dict]:
    items = []
    for line in stdout.strip().splitlines():
        if "|||" not in line:
            continue
        vid_id, title = (part.strip() for part in line.split("|||", 1))
        if vid_id and title:
            items.append({
                "id": vid_id,
                "title": title,
                "url": f"https://www.youtube.com/watch?v={vid_id}",
            })
    return items


def ask_index(prompt: str, total: int) -> int | None:
    choice = input(prompt).strip()
    if not choice.isdigit():
        print("[!] Sayı girin.")
        return None
    idx = int(choice) - 1
    if not 0 <= idx < total:
        print(f"[!] 1 ile {total} arasında girin.")
        return None
    return idx


def load_cache() -> dict:
    if os.path.isfile(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            print(f"[!] Cache bozuk, sıfırlanıyor: {e}\n")
    return {"playlist_url": PLAYLIST_URL, "last_updated": None, "items": []}


def save_cache(items: list[dict]) -> None:
    data = {
        "playlist_url": PLAYLIST_URL,
        "last_updated": datetime.now().isoformat(timespec="seconds"),
        "total": len(items),
        "items": items,
    }
    tmp = CACHE_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CACHE_FILE)
        print(f"[+] Cache güncellendi: {CACHE_FILE} ({len(items)} şarkı)\n")
    except OSError as e:
        print(f"[!] Cache yazılamadı: {e}\n")


def merge_with_cache(fresh: list[dict], cached: list[dict]) -> list[dict]:
    fresh_ids = {i["id"] for i in fresh}
    return fresh + [i for i in cached if i["id"] not in fresh_ids]


def ytdlp_base_cmd() -> list[str]:
    cmd = ["yt-dlp", "--ignore-errors", "--no-warnings"]
    if os.path.isfile(COOKIES_FILE):
        cmd += ["--cookies", COOKIES_FILE]
    return cmd


def fetch_chunk(start: int, end: int) -> list[dict]:
    cmd = ytdlp_base_cmd() + [
        "--flat-playlist",
        "--playlist-items", f"{start}-{end}",
        "--print", "%(id)s|||%(title)s",
        PLAYLIST_URL,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    return parse_print_output(result.stdout)


def fetch_from_youtube() -> list[dict]:
    print("[+] Playlist YouTube'dan parça parça çekiliyor...\n")
    if not os.path.isfile(COOKIES_FILE):
        print("[!] cookies.txt bulunamadı, anonim devam ediliyor.\n")

    all_items: list[dict] = []
    seen_ids: set[str] = set()
    empty_streak = 0
    start = 1

    while True:
        end = start + CHUNK_SIZE - 1
        print(f"[~] {start}-{end} aralığı çekiliyor...", end=" ", flush=True)

        new_items = [i for i in fetch_chunk(start, end) if i["id"] not in seen_ids]

        if not new_items:
            empty_streak += 1
            print(f"boş (ardışık boş: {empty_streak}/{MAX_EMPTY_CHUNKS})")
            if empty_streak >= MAX_EMPTY_CHUNKS:
                print("[+] Playlist sonu algılandı.\n")
                break
        else:
            empty_streak = 0
            seen_ids.update(i["id"] for i in new_items)
            all_items.extend(new_items)
            print(f"{len(new_items)} şarkı → toplam: {len(all_items)}")

        start += CHUNK_SIZE
        time.sleep(SLEEP_BETWEEN_CHUNKS)

    return all_items


def fetch_single_video(url: str) -> dict | None:
    cmd = ytdlp_base_cmd() + [
        "--no-playlist",
        "--skip-download",
        "--print", "%(id)s|||%(title)s",
        normalize_video_url(url),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    items = parse_print_output(result.stdout)
    if items:
        return items[0]

    print(f"[!] yt-dlp çıkış kodu: {result.returncode}")
    if result.stderr.strip():
        print(f"[!] stderr:\n{result.stderr.strip()}")
    return None


def get_playlist_items() -> list[dict]:
    cache = load_cache()
    cached = cache.get("items", [])

    if cached:
        print(f"[i] Cache: {len(cached)} şarkı (son güncelleme: {cache.get('last_updated') or 'hiç'})")

    fresh = fetch_from_youtube()

    if not fresh:
        if cached:
            print(f"[!] YouTube'dan hiç veri gelmedi, cache kullanılıyor ({len(cached)} şarkı).\n")
        return cached

    if len(fresh) <= CACHE_THRESHOLD:
        if cached:
            print(f"[!] YouTube sadece {len(fresh)} şarkı verdi (eşik: {CACHE_THRESHOLD}).")
            print(f"[+] Cache kullanılıyor: {len(cached)} şarkı.\n")
            return cached
        print(f"[!] YouTube {len(fresh)} şarkı verdi ve cache yok, eldekiyle devam.\n")
        return fresh

    merged = merge_with_cache(fresh, cached)
    if len(merged) > len(cached):
        save_cache(merged)
    else:
        print("[i] Cache zaten güncel, değişiklik yok.\n")
    return merged


def mpv_kv(key: str, value: str) -> str:
    return f"{key}=%{len(value)}%{value}"


def build_mpv_cmd(url: str, client: str | None, use_cookies: bool, fmt: str | None) -> list[str]:
    raw_opts = []
    if client:
        raw_opts.append(mpv_kv("extractor-args", f"youtube:player_client={client}"))
    if use_cookies:
        raw_opts.append(mpv_kv("cookies", COOKIES_FILE))

    cmd = [
        "mpv",
        "--no-video",
        "--cache=yes",
        "--demuxer-readahead-secs=20",
    ]
    if fmt:
        cmd.append(f"--ytdl-format={fmt}")
    if raw_opts:
        cmd.append("--ytdl-raw-options=" + ",".join(raw_opts))
    cmd.append(url)
    return cmd


def play_audio(video_id: str, title: str) -> str:
    url = f"https://www.youtube.com/watch?v={video_id}"
    print(f"\n♪ Çalıyor: {title}\n")

    attempts: list[tuple[str | None, bool, str | None]] = [(c, False, None) for c in PLAYER_CLIENTS]
    attempts.append((None, False, AUDIO_FORMAT_FALLBACK))
    if os.path.isfile(COOKIES_FILE):
        attempts.append((None, True, None))
        attempts.append((None, True, AUDIO_FORMAT_FALLBACK))

    for n, (client, use_cookies, fmt) in enumerate(attempts, start=1):
        label = client or "varsayılan"
        if fmt:
            label += f" + format({fmt})"
        if use_cookies:
            label += " + çerez"
        try:
            code = subprocess.call(build_mpv_cmd(url, client, use_cookies, fmt))
        except KeyboardInterrupt:
            return "interrupted"

        if code == 0:
            return "ok"
        if code == 4:
            return "interrupted"

        if n < len(attempts):
            print(f"[!] '{label}' ile açılamadı, sıradaki deneniyor...")

    print(f"[!] Hiçbir yöntem çalışmadı, atlanıyor: {title}")
    return "failed"


def play_queue(queue: list[dict]) -> None:
    print("[i] Menüye dönmek için Ctrl+C, mpv'den sonraki şarkıya geçmek için '>' veya Enter.\n")
    failed = 0
    for item in queue:
        status = play_audio(item["id"], item["title"])
        if status == "interrupted":
            print("\n[i] Durduruldu, menüye dönülüyor.")
            break
        if status == "failed":
            failed += 1
    if failed:
        print(f"[i] {failed} şarkı çalınamadı.")


def show_menu() -> None:
    print("\n1 - Sırayla çal")
    print("2 - Karışık çal")
    print("3 - Manuel seç")
    print("4 - İlk şarkıyı seç, sonrasını karışık çal")
    print("5 - Cache'e şarkı ekle (link ile)")
    print("6 - Cache'den şarkı çıkar")
    print("7 - Numaradan başlayıp sırayla çal")
    print("0 - Çıkış")


def print_songs(items: list[dict]) -> None:
    for i, item in enumerate(items, start=1):
        print(f"{i:>4}. {item['title']}")


def add_to_cache(items: list[dict]) -> list[dict]:
    url = input("\nEklemek istediğiniz şarkının YouTube linkini girin: ").strip()
    if not url:
        print("[!] Link girilmedi.\n")
        return items

    print("[~] Video bilgisi alınıyor...")
    video = fetch_single_video(url)
    if not video:
        print("[!] Video bilgisi alınamadı. Linki kontrol edin.\n")
        return items

    if any(i["id"] == video["id"] for i in items):
        print(f"[!] Bu şarkı zaten listede: {video['title']}\n")
        return items

    items.append(video)
    save_cache(items)
    print(f"[+] Eklendi: {video['title']}\n")
    return items


def remove_from_cache(items: list[dict]) -> list[dict]:
    if not items:
        print("[!] Liste boş.\n")
        return items

    print("\n--- Şarkı Listesi ---")
    print_songs(items)

    choice = input("\nÇıkarmak istediğiniz şarkının numarası (0 = iptal): ").strip()
    if choice == "0":
        return items
    if not choice.isdigit():
        print("[!] Lütfen bir sayı girin.\n")
        return items

    idx = int(choice) - 1
    if not 0 <= idx < len(items):
        print(f"[!] 1 ile {len(items)} arasında bir numara girin.\n")
        return items

    removed = items.pop(idx)
    save_cache(items)
    print(f"[+] Çıkarıldı: {removed['title']}\n")
    return items


def manual_select(items: list[dict]) -> None:
    print_songs(items)
    while True:
        choice = input("\nŞarkı no (0 = geri): ").strip()
        if choice == "0":
            return
        if not choice.isdigit():
            print("[!] Sayı girin.")
            continue
        idx = int(choice) - 1
        if 0 <= idx < len(items):
            if play_audio(items[idx]["id"], items[idx]["title"]) == "interrupted":
                print("\n[i] Durduruldu.")
        else:
            print(f"[!] 1 ile {len(items)} arasında girin.")


def first_then_shuffle(items: list[dict]) -> None:
    print_songs(items)
    idx = ask_index("\nİlk şarkının numarası: ", len(items))
    if idx is None:
        return
    rest = [s for i, s in enumerate(items) if i != idx]
    random.shuffle(rest)
    print("\n[+] Seçilen şarkı, ardından karışık liste çalınacak...")
    play_queue([items[idx]] + rest)


def play_from_number(items: list[dict]) -> None:
    print_songs(items)
    idx = ask_index("\nBaşlangıç şarkısının numarası: ", len(items))
    if idx is None:
        return
    print(f"\n[+] '{items[idx]['title']}' şarkısından itibaren sırayla çalınıyor...")
    play_queue(items[idx:])


def check_dependencies() -> None:
    missing = [name for name in ("yt-dlp", "mpv") if shutil.which(name) is None]
    if missing:
        print(f"[!] Şu programlar bulunamadı: {', '.join(missing)}")
        print("    yt-dlp: pip install -U \"yt-dlp[default]\"")
        print("    mpv:    sisteminizin paket yöneticisiyle kurun")
        sys.exit(1)


def main() -> None:
    check_dependencies()

    if RAW_URL == "PlaylistURL":
        print("[!] Önce scriptin başındaki RAW_URL değişkenine playlist linkini yazın.")
        sys.exit(1)

    items = get_playlist_items()

    if not items:
        print("[!] Hiç şarkı bulunamadı.")
        print("    yt-dlp'yi güncelleyin: pip install -U \"yt-dlp[default]\"")
        print("    cookies.txt dosyasını scriptin yanına koyun.")
        sys.exit(1)

    print(f"Toplam {len(items)} şarkı yüklendi.")

    while True:
        show_menu()
        try:
            mode = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break

        if mode == "0":
            break
        elif mode == "1":
            play_queue(items)
        elif mode == "2":
            shuffled = items[:]
            random.shuffle(shuffled)
            play_queue(shuffled)
        elif mode == "3":
            manual_select(items)
        elif mode == "4":
            first_then_shuffle(items)
        elif mode == "5":
            items = add_to_cache(items)
        elif mode == "6":
            items = remove_from_cache(items)
        elif mode == "7":
            play_from_number(items)
        else:
            print("[!] Geçersiz seçim.")


if __name__ == "__main__":
    main()
