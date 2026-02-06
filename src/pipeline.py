import argparse
import asyncio
import json
import logging
import random
import re
import textwrap
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List

import requests
from bs4 import BeautifulSoup
from deep_translator import GoogleTranslator
from moviepy import AudioFileClip, CompositeVideoClip, ImageClip, TextClip

ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = ROOT / "output"
LOG_DIR = ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)

HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) ghost-story-generator/0.1"}

logging.basicConfig(
    filename=LOG_DIR / "pipeline.log",
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)


@dataclass
class Story:
    source: str
    title: str
    text: str
    url: str


def retry(operation: Callable[[], any], operation_name: str, attempts: int = 3):
    last_exc = None
    for i in range(1, attempts + 1):
        try:
            logging.info("%s attempt %s/%s", operation_name, i, attempts)
            return operation()
        except Exception as exc:  # noqa
            last_exc = exc
            logging.warning("%s failed on attempt %s/%s: %s", operation_name, i, attempts, exc)
    raise RuntimeError(f"{operation_name} failed after {attempts} attempts") from last_exc


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def crawl_reddit(subreddit: str, limit: int = 10) -> List[Story]:
    url = f"https://www.reddit.com/r/{subreddit}/top/.json?t=week&limit={limit}"
    res = requests.get(url, headers=HEADERS, timeout=25)
    res.raise_for_status()
    payload = res.json()
    stories = []
    for child in payload.get("data", {}).get("children", []):
        data = child.get("data", {})
        body = clean_text(data.get("selftext", ""))
        if len(body) < 350:
            continue
        stories.append(
            Story(
                source=f"reddit:{subreddit}",
                title=data.get("title", "Untitled"),
                text=body[:5000],
                url=f"https://www.reddit.com{data.get('permalink', '')}",
            )
        )
    return stories


def crawl_rss(source_name: str, feed_url: str, limit: int = 12) -> List[Story]:
    res = requests.get(feed_url, headers=HEADERS, timeout=25)
    res.raise_for_status()
    root = ET.fromstring(res.content)
    stories: List[Story] = []
    for item in root.findall(".//item")[:limit]:
        title = item.findtext("title") or "Untitled"
        link = item.findtext("link") or feed_url
        description = item.findtext("description") or ""
        txt = clean_text(BeautifulSoup(description, "html.parser").get_text(" "))
        if len(txt) < 250:
            continue
        stories.append(Story(source=source_name, title=title, text=txt[:5000], url=link))
    return stories


def crawl_gutendex(limit: int = 10) -> List[Story]:
    url = "https://gutendex.com/books?search=ghost+horror"
    res = requests.get(url, headers=HEADERS, timeout=25)
    res.raise_for_status()
    data = res.json()
    stories: List[Story] = []
    for b in data.get("results", [])[:limit]:
        formats = b.get("formats", {})
        txt_url = formats.get("text/plain; charset=us-ascii") or formats.get("text/plain")
        if not txt_url:
            continue
        try:
            book_text = requests.get(txt_url, headers=HEADERS, timeout=30).text
            cleaned = clean_text(book_text)
            if len(cleaned) < 800:
                continue
            excerpt = cleaned[:5000]
            stories.append(
                Story(
                    source="gutendex",
                    title=b.get("title", "Untitled"),
                    text=excerpt,
                    url=b.get("url", txt_url),
                )
            )
        except Exception as exc:
            logging.warning("gutendex item failed: %s", exc)
    return stories


def crawl_all_stories() -> List[Story]:
    primary_sources = [
        ("reddit_nosleep", lambda: crawl_reddit("nosleep")),
        ("creepypasta_feed", lambda: crawl_rss("creepypasta", "https://feeds.feedburner.com/creepypasta")),
        ("gutendex_horror", crawl_gutendex),
    ]
    fallback_sources = [
        ("reddit_shortscarystories", lambda: crawl_reddit("shortscarystories")),
        ("scaryforkids", lambda: crawl_rss("scaryforkids", "https://www.scaryforkids.com/feed/")),
    ]

    all_stories: List[Story] = []
    for name, fn in primary_sources:
        try:
            all_stories.extend(retry(fn, f"crawl:{name}", attempts=3))
        except Exception as exc:
            logging.error("Primary source %s unavailable: %s", name, exc)

    if len(all_stories) < 3:
        logging.warning("Primary sources insufficient (%s). Activating fallback sources.", len(all_stories))
        for name, fn in fallback_sources:
            try:
                all_stories.extend(retry(fn, f"crawl_fallback:{name}", attempts=3))
            except Exception as exc:
                logging.error("Fallback source %s unavailable: %s", name, exc)

    if not all_stories:
        raise RuntimeError("No stories crawled from any source")

    random.shuffle(all_stories)
    return all_stories


def translate_vi(text: str) -> str:
    text = text[:4500]
    try:
        return clean_text(retry(lambda: GoogleTranslator(source="auto", target="vi").translate(text), "translate_google", attempts=3))
    except Exception as exc:
        logging.warning("Translate fallback to original text: %s", exc)
        return text


async def edge_tts_save(text: str, output_mp3: Path, voice: str = "vi-VN-HoaiMyNeural") -> None:
    import edge_tts

    communicate = edge_tts.Communicate(text=text, voice=voice)
    await communicate.save(str(output_mp3))


def synthesize_audio(text: str, output_mp3: Path) -> None:
    output_mp3.parent.mkdir(exist_ok=True, parents=True)
    try:
        retry(lambda: asyncio.run(edge_tts_save(text, output_mp3)), "tts_edge", attempts=3)
        return
    except Exception as exc:
        logging.warning("Edge-TTS unavailable, fallback gTTS: %s", exc)

    from gtts import gTTS

    retry(lambda: gTTS(text=text, lang="vi").save(str(output_mp3)), "tts_gtts", attempts=3)


def fetch_image(prompt: str, output_jpg: Path) -> Path:
    output_jpg.parent.mkdir(exist_ok=True, parents=True)

    def _pollinations():
        safe_prompt = requests.utils.quote(prompt)
        url = f"https://image.pollinations.ai/prompt/{safe_prompt}?width=1280&height=720&seed={random.randint(1, 999999)}"
        r = requests.get(url, headers=HEADERS, timeout=40)
        r.raise_for_status()
        output_jpg.write_bytes(r.content)

    def _picsum_fallback():
        url = f"https://picsum.photos/1280/720?random={random.randint(1, 99999)}"
        r = requests.get(url, headers=HEADERS, timeout=40)
        r.raise_for_status()
        output_jpg.write_bytes(r.content)

    try:
        retry(_pollinations, "image_pollinations", attempts=3)
    except Exception as exc:
        logging.warning("Pollinations failed, fallback to Picsum: %s", exc)
        retry(_picsum_fallback, "image_picsum", attempts=3)
    return output_jpg


def render_video(image_path: Path, audio_path: Path, title: str, output_mp4: Path) -> None:
    output_mp4.parent.mkdir(exist_ok=True, parents=True)
    audio = AudioFileClip(str(audio_path))
    base = ImageClip(str(image_path)).with_duration(audio.duration).resized((1280, 720))
    wrapped = "\n".join(textwrap.wrap(title[:120], width=35))
    caption = TextClip(
        text=wrapped,
        font_size=48,
        color="white",
        method="caption",
        size=(1100, 220),
        stroke_color="black",
        stroke_width=2,
    ).with_duration(audio.duration).with_position(("center", 40))
    final = CompositeVideoClip([base, caption]).with_audio(audio)
    final.write_videofile(str(output_mp4), fps=24, codec="libx264", audio_codec="aac", logger=None)
    audio.close()
    final.close()


def process_story(story: Story, idx: int) -> Dict[str, str]:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", story.title.lower()).strip("-")[:40] or f"story-{idx}"
    work_dir = OUTPUT_DIR / f"video_{idx:02d}_{slug}"
    work_dir.mkdir(exist_ok=True, parents=True)

    vi_text = translate_vi(story.text)
    script_text = f"{story.title}. {vi_text[:3800]}"

    audio_file = work_dir / "audio.mp3"
    image_file = work_dir / "cover.jpg"
    video_file = work_dir / "final.mp4"

    retry(lambda: synthesize_audio(script_text, audio_file), "pipeline_tts", attempts=3)
    retry(lambda: fetch_image(f"horror cinematic scene, night, fog, {story.title}", image_file), "pipeline_image", attempts=3)
    retry(lambda: render_video(image_file, audio_file, story.title, video_file), "pipeline_render", attempts=3)

    meta = {
        "source": story.source,
        "title": story.title,
        "url": story.url,
        "video": str(video_file.relative_to(ROOT)),
        "audio": str(audio_file.relative_to(ROOT)),
        "image": str(image_file.relative_to(ROOT)),
    }
    (work_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    logging.info("Completed %s", video_file)
    return meta


def run(target_videos: int = 3) -> List[Dict[str, str]]:
    stories = crawl_all_stories()
    created = []
    for story in stories:
        if len(created) >= target_videos:
            break
        try:
            created.append(process_story(story, len(created) + 1))
        except Exception as exc:
            logging.exception("Crash processing %s: %s", story.url, exc)
    if len(created) < target_videos:
        raise RuntimeError(f"Only generated {len(created)}/{target_videos} videos")
    return created


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=3)
    args = parser.parse_args()
    print(json.dumps(run(args.count), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
