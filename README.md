# flbooru

flbooru is a self-hosted image and video gallery built with Flask and PostgreSQL. It organizes media with tags and provides search, favorites, and integration with Stable Diffusion compatible APIs for image generation. 

## Features

- Upload images and videos from your device or a public URL, with previews and thumbnails.
- Browse a gallery with pagination or infinite scrolling; search by tag, exclusions, `OR`, and upload date (`before:YYYY-MM-DD` and `after:YYYY-MM-DD`).
- Manage tags, categories, and implied tags; save favorites and hide tags per user.
- Detect visually similar image uploads, download resized versions, and optionally upscale images with an OpenCV model.
- Optionally suggest image tags using local CLIP models.
- Optionally generate images with a Stable Diffusion WebUI API, including prompts, LoRAs, and reusable presets.
- Register user accounts and manage site-wide options from an admin account.

## Setup with Docker Compose

1. Install Docker with Compose.
2. Copy the example configuration and replace all `replace-with-...` values with your own long random secrets:

   ```sh
   cp .env.example .env
   ```

   On PowerShell, use `Copy-Item .env.example .env` instead.

3. Start the services:

   ```sh
   docker compose up --build -d
   ```

4. Open <http://localhost:8000>. Log in with `ADMIN_USERNAME` and `ADMIN_PASSWORD` from `.env`. The database schema and admin account are created on startup. User uploads and database data are stored in Docker volumes.

## Optional models and generation

Model assets are excluded from Git. The repository keeps `models/` and `models/clip/` with `.gitkeep` files. Supply your own compatible assets at these paths before enabling their features:

| Feature | Required files | Setting |
| --- | --- | --- |
| CLIP tag suggestions | `models/clip/clip_vision.onnx`, `clip_text.onnx`, `clip_tokenizer.json`, `tag_vocabulary.txt` | `AUTOTAG_ENABLED=true` in `.env` |
| Image upscaling | `models/FSRCNN_x4.pb` for the default model; other supported names are `ESPCN_x4.pb` and `EDSR_x4.pb` | `UPSCALE_ENABLED=true` in `.env` |

For image generation, set `SD_ENABLED=true`, and set `SD_API_URL` to an Stable Diffusion API address reachable from the web container.
