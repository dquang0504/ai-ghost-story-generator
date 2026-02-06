# AI Ghost Story Generator (MVP)

Pipeline tự động hóa tạo video truyện ma theo luồng:

`Crawl -> Dịch thuật (Việt hóa) -> Tạo Audio -> Tạo Ảnh -> Render`

## 3 nguồn truyện ma chính

1. Reddit `r/nosleep` (nếu bị chặn sẽ tự fallback).
2. Creepypasta feed (FeedBurner mirror).
3. Gutendex (Project Gutenberg, truyện/tiểu thuyết horror public domain).

## Free stack sử dụng

- **TTS**: `edge-tts` (Microsoft voices, miễn phí), fallback `gTTS` khi edge bị chặn mạng.
- **Ảnh**: `Pollinations.ai` miễn phí, fallback `Picsum` khi API lỗi.
- **Render video**: `MoviePy` (có thể thay bằng Remotion ở phase sau).

## Self-healing

- Retry tối đa **3 lần** cho từng bước: crawl, dịch, TTS, ảnh, render.
- Nếu nguồn chính không đủ dữ liệu: tự chuyển sang nguồn dự phòng (`r/shortscarystories`, `scaryforkids`).
- Nếu một story bị crash ở render: log lỗi và tiếp tục story kế tiếp cho tới khi đủ số video.

## Cài đặt

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Chạy tạo video

```bash
python src/pipeline.py --count 3
```

Đầu ra:
- Video/audio/ảnh trong thư mục `output/`
- Log tại `logs/pipeline.log`
