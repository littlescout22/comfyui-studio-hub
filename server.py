#!/usr/bin/env python3
"""ComfyUI Studio — portable local catalog, LLM prompt studio, and Civitai downloader."""
import base64
import html as html_mod
import io
import json
import os
import re
import shutil
import socket
import struct
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")

MODEL_NAMES = {
    "AN": "Anima",
    "IL": "Illustrious",
    "K2": "Krea 2",
    "PN": "Pony",
    "FL": "Flux",
    "SD15": "SD 1.5",
    "W2": "Wan 2.2",
    "Wan22": "Wan 2.2",
}
CAT_NAMES = {
    "Перс": "Персонаж",
    "Уск": "Ускоритель",
}

DOWNLOAD_STATE = {"active": False, "progress": 0, "status": "", "error": "", "done": False}
DOWNLOAD_LOCK = threading.Lock()


def load_config():
    cfg = {
        "comfy_dir": "",
        "civitai_api_key": "",
        "ollama_url": "http://127.0.0.1:11434",
        "port": 8765,
        "guide_file": "",
    }
    if os.path.exists(CONFIG_PATH):
        try:
            cfg.update(json.load(open(CONFIG_PATH, encoding="utf-8")))
        except Exception:
            pass
    if not cfg["comfy_dir"]:
        for cand in [
            os.path.join(APP_DIR, "ComfyUI"),
            os.path.abspath(os.path.join(APP_DIR, "..", "ComfyUI")),
            "/mnt/Storage/ComfyUI",
            os.path.expanduser("~/ComfyUI"),
        ]:
            if os.path.isdir(os.path.join(cand, "models")):
                cfg["comfy_dir"] = cand
                break
    return cfg


def save_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def strip_html(raw):
    if not raw:
        return ""
    txt = re.sub(r"<[^>]+>", " ", str(raw))
    txt = html_mod.unescape(txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:260] + ("..." if len(txt) > 260 else "")


def infer_model_cat(rel_path, fname):
    m = re.match(r"^\[([^\]]+)\]\[([^\]]+)\]\s*(.+)$", fname)
    if m:
        short_clean = re.sub(r"\.safetensors$", "", m.group(3), flags=re.IGNORECASE).replace("_", " ").strip()
        return MODEL_NAMES.get(m.group(1), m.group(1)), CAT_NAMES.get(m.group(2), m.group(2)), short_clean
    low = rel_path.lower()
    model = "Другая"
    if "anima" in low or low.startswith("an"):
        model = "Anima"
    elif "illustrious" in low or "illus" in low:
        model = "Illustrious"
    elif "krea" in low:
        model = "Krea 2"
    elif "pony" in low:
        model = "Pony"
    elif "flux" in low:
        model = "Flux"
    elif "wan" in low:
        model = "Wan 2.2"
    return model, "Без категории", os.path.splitext(fname)[0].replace("_", " ").strip()


def find_preview(full_path):
    stem = os.path.splitext(full_path)[0]
    for suffix in (".png", ".jpg", ".jpeg", ".webp", ".preview.png", ".preview.jpg", ".preview.webp"):
        cand = stem + suffix
        if os.path.exists(cand):
            return cand
    return ""


def read_sidecar_meta(full_path):
    stem = os.path.splitext(full_path)[0]
    for suffix in (".civitai.info", ".json"):
        cand = stem + suffix
        if os.path.exists(cand):
            try:
                meta = json.load(open(cand, encoding="utf-8"))
                tw = meta.get("trainedWords") or meta.get("trigger_words") or []
                tags = ", ".join(str(x).strip() for x in tw if str(x).strip()) if isinstance(tw, list) else str(tw or "")
                desc = meta.get("description") or ""
                base = meta.get("baseModel") or ""
                return tags, strip_html(desc), base
            except Exception:
                pass
    txt_cand = stem + ".txt"
    if os.path.exists(txt_cand):
        try:
            t = open(txt_cand, encoding="utf-8").read().strip()
            if t and len(t) < 500:
                return t, "", ""
        except Exception:
            pass
    return "", "", ""


def normalize_base_model(base):
    if not base:
        return ""
    b = base.lower()
    if "illustrious" in b:
        return "Illustrious"
    if "pony" in b:
        return "Pony"
    if "flux" in b:
        return "Flux"
    if "wan" in b:
        return "Wan 2.2"
    if "sd 1.5" in b or "sd1.5" in b:
        return "SD 1.5"
    if "sdxl" in b:
        return "SDXL"
    if "anima" in b:
        return "Anima"
    return base


def parse_guide(guide_path):
    guide_map = {}
    if not guide_path or not os.path.exists(guide_path):
        return guide_map
    guide_txt = open(guide_path, encoding="utf-8", errors="replace").read()
    for b in guide_txt.split("\n• ")[1:]:
        lines = [l.strip() for l in b.strip().splitlines() if l.strip()]
        if not lines:
            continue
        name = lines[0]
        desc, tags = "", ""
        for l in lines[1:]:
            if l.startswith("Что это:"):
                desc = l.replace("Что это:", "", 1).strip()
            elif l.startswith("Теги:"):
                tags = l.replace("Теги:", "", 1).strip()
        guide_map[name] = (desc, tags)
    return guide_map


def extract_png_meta_bytes(raw_bytes):
    res = {"positive": "", "negative": "", "seed": "", "steps": "", "cfg": "", "sampler": "", "model": "", "loras": [], "size": ""}
    if not raw_bytes or raw_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        return res
    chunks = {}
    try:
        bio = io.BytesIO(raw_bytes[8:])
        while True:
            raw_len = bio.read(4)
            if len(raw_len) < 4:
                break
            length = struct.unpack(">I", raw_len)[0]
            ctype = bio.read(4)
            data = bio.read(length)
            bio.read(4)
            if ctype == b"IHDR" and len(data) >= 8:
                w, h = struct.unpack(">II", data[:8])
                res["size"] = f"{w}×{h}"
            elif ctype == b"tEXt" and b"\x00" in data:
                k, v = data.split(b"\x00", 1)
                chunks[k.decode("latin-1", "replace")] = v.decode("utf-8", "replace")
            elif ctype == b"iTXt" and b"\x00" in data:
                k, rest = data.split(b"\x00", 1)
                if len(rest) >= 2:
                    comp = rest[0]
                    parts = rest[2:].split(b"\x00", 3)
                    txt_b = parts[-1] if parts else b""
                    if comp == 1:
                        try:
                            txt_b = zlib.decompress(txt_b)
                        except Exception:
                            txt_b = b""
                    chunks[k.decode("latin-1", "replace")] = txt_b.decode("utf-8", "replace")
            elif ctype == b"IEND":
                break
    except Exception:
        return res

    if "parameters" in chunks:
        p = chunks["parameters"]
        neg_idx = p.find("\nNegative prompt:")
        steps_idx = p.find("\nSteps:")
        if neg_idx != -1:
            res["positive"] = p[:neg_idx].strip()
            end_neg = steps_idx if steps_idx != -1 else len(p)
            res["negative"] = p[neg_idx + len("\nNegative prompt:"):end_neg].strip()
        else:
            res["positive"] = (p[:steps_idx] if steps_idx != -1 else p).strip()
        for rx, key in [
            (r"Seed:\s*(\d+)", "seed"),
            (r"Steps:\s*(\d+)", "steps"),
            (r"CFG scale:\s*([\d.]+)", "cfg"),
            (r"Sampler:\s*([^,\n]+)", "sampler"),
            (r"Model:\s*([^,\n]+)", "model"),
            (r"Size:\s*(\d+x\d+)", "size"),
        ]:
            m = re.search(rx, p)
            if m and not res[key]:
                res[key] = m.group(1).strip()
        if res["positive"] and res["positive"].lower() != "unknown":
            return res
        res = {"positive": "", "negative": "", "seed": "", "steps": "", "cfg": "", "sampler": "", "model": "", "loras": [], "size": res["size"]}

    if "prompt" in chunks:
        try:
            graph = json.loads(chunks["prompt"])
            loras_found = []
            for node in graph.values():
                ct = node.get("class_type", "")
                inp = node.get("inputs") or {}
                if ("CheckpointLoader" in ct or "UNet" in ct or "Unet" in ct) and not res["model"]:
                    for mk in ("ckpt_name", "unet_name", "model_name"):
                        if isinstance(inp.get(mk), str) and inp[mk].strip():
                            res["model"] = os.path.basename(inp[mk].strip())
                            break
                if "LoraLoader" in ct and isinstance(inp.get("lora_name"), str):
                    ln = os.path.basename(inp["lora_name"])
                    st = inp.get("strength_model", "")
                    loras_found.append(f"{ln} ({st})" if st != "" else ln)
                if "Power Lora Loader" in ct:
                    for lk, lv in inp.items():
                        if isinstance(lv, dict) and lv.get("on") and lv.get("lora"):
                            loras_found.append(f"{os.path.basename(lv['lora'])} ({lv.get('strength','')})")
                if "KSampler" in ct:
                    if not res["seed"] and inp.get("seed") is not None:
                        res["seed"] = str(inp["seed"])
                    if not res["steps"] and inp.get("steps") is not None:
                        res["steps"] = str(inp["steps"])
                    if not res["cfg"] and inp.get("cfg") is not None:
                        res["cfg"] = str(inp["cfg"])
                    if not res["sampler"] and inp.get("sampler_name"):
                        sch = inp.get("scheduler", "")
                        res["sampler"] = f"{inp['sampler_name']} / {sch}" if sch else str(inp["sampler_name"])
                    for key in ("positive", "negative"):
                        link = inp.get(key)
                        if isinstance(link, list) and link and not res[key]:
                            src = graph.get(str(link[0])) or {}
                            txt = (src.get("inputs") or {}).get("text")
                            if isinstance(txt, str) and txt.strip():
                                res[key] = txt.strip()
            res["loras"] = loras_found
            if not res["positive"]:
                texts = []
                for node in graph.values():
                    ct = node.get("class_type", "")
                    inp = node.get("inputs") or {}
                    if "CLIPTextEncode" in ct and isinstance(inp.get("text"), str) and inp["text"].strip():
                        texts.append(inp["text"].strip())
                if texts:
                    res["positive"] = texts[0]
                if len(texts) > 1 and not res["negative"]:
                    res["negative"] = texts[1]
        except Exception:
            pass
    return res


def extract_png_meta(filepath):
    if not filepath.lower().endswith(".png") or not os.path.isfile(filepath):
        return {"positive": "", "negative": "", "seed": "", "steps": "", "cfg": "", "sampler": "", "model": "", "loras": [], "size": ""}
    try:
        with open(filepath, "rb") as f:
            return extract_png_meta_bytes(f.read())
    except Exception:
        return {"positive": "", "negative": "", "seed": "", "steps": "", "cfg": "", "sampler": "", "model": "", "loras": [], "size": ""}


def resolve_output_path(cfg, rel):
    comfy_dir = cfg.get("comfy_dir", "")
    if not comfy_dir or not rel:
        return None
    out_root = os.path.realpath(os.path.join(comfy_dir, "output"))
    target = os.path.realpath(os.path.join(out_root, rel))
    if target.startswith(out_root + os.sep) and os.path.isfile(target):
        return target
    return None


def scan_gallery(cfg, scope="recent", date_f="Все", model_f="Все", limit=180):
    comfy_dir = cfg.get("comfy_dir", "")
    out_root = os.path.join(comfy_dir, "output") if comfy_dir else ""
    if not out_root or not os.path.isdir(out_root):
        return {"items": [], "total": 0, "dates": ["Все"], "models": ["Все"]}

    if scope == "favorites":
        scan_root = os.path.join(out_root, "Избранное")
    elif scope == "forge":
        scan_root = os.path.join(out_root, "Архив_Ранние", "Forge_и_Neo")
    elif scope == "archive":
        scan_root = os.path.join(out_root, "Архив_Ранние")
    else:
        scan_root = out_root

    if not os.path.isdir(scan_root):
        return {"items": [], "total": 0, "dates": ["Все"], "models": ["Все"]}

    all_items = []
    dates_set, models_set = set(), set()
    for root, _, files in os.walk(scan_root):
        rel_dir = os.path.relpath(root, out_root)
        if scope == "recent" and (rel_dir.startswith("Избранное") or rel_dir.startswith("Архив_Ранние")):
            continue
        if scope == "archive" and "Forge_и_Neo" in rel_dir:
            continue
        for f in files:
            if not f.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                continue
            fp = os.path.join(root, f)
            rel = os.path.relpath(fp, out_root)
            mtime = os.path.getmtime(fp)
            m_d = re.search(r"(20\d{2}-\d{2}-\d{2})", rel)
            d_str = m_d.group(1) if m_d else datetime.fromtimestamp(mtime).strftime("%Y-%m-%d")
            parts = rel.split(os.sep)
            if "Forge_и_Neo" in parts:
                m_str = "Forge Grids" if "Forge_Grids" in parts else "Forge / Neo"
            else:
                m_str = parts[-2] if len(parts) >= 2 else "ComfyUI"
                if re.match(r"^20\d{2}-\d{2}-\d{2}$", m_str):
                    m_str = "ComfyUI"
            dates_set.add(d_str)
            models_set.add(m_str)
            if (date_f == "Все" or date_f == d_str) and (model_f == "Все" or model_f == m_str):
                all_items.append({
                    "rel": rel,
                    "name": f,
                    "date": d_str,
                    "model": m_str,
                    "mtime": mtime,
                    "url": f"/output_img?rel={quote(rel)}",
                })

    all_items.sort(key=lambda x: x["mtime"], reverse=True)
    return {
        "items": all_items[:limit],
        "total": len(all_items),
        "dates": ["Все"] + sorted(dates_set, reverse=True),
        "models": ["Все"] + sorted(models_set),
    }


def scan_data(cfg):
    comfy_dir = cfg.get("comfy_dir", "")
    guide_path = cfg.get("guide_file") or os.path.join(os.path.expanduser("~/Desktop"), "loras_tags_guide.txt")
    guide_map = parse_guide(guide_path)

    loras = []
    loras_dir = os.path.join(comfy_dir, "models", "loras") if comfy_dir else ""
    if loras_dir and os.path.isdir(loras_dir):
        for root, _, files in os.walk(loras_dir):
            for fname in sorted(files):
                if not fname.lower().endswith(".safetensors"):
                    continue
                full_path = os.path.join(root, fname)
                rel_path = os.path.relpath(full_path, loras_dir)
                model, cat, short = infer_model_cat(rel_path, fname)
                s_tags, s_desc, s_base = read_sidecar_meta(full_path)
                if fname in guide_map:
                    desc, tags = guide_map[fname]
                elif rel_path in guide_map:
                    desc, tags = guide_map[rel_path]
                else:
                    desc = s_desc or "Новая LoRA (найдена в папке models/loras)"
                    tags = s_tags
                    if s_base and model == "Другая":
                        model = normalize_base_model(s_base) or model
                prev_path = find_preview(full_path)
                img_url = f"/local_img?path={quote(prev_path)}" if prev_path else ""
                loras.append({
                    "name": rel_path if rel_path != fname else fname,
                    "short": short,
                    "model": model,
                    "cat": cat,
                    "desc": desc,
                    "tags": "" if tags.startswith("(") else tags,
                    "tags_display": tags if tags else "(теги не указаны)",
                    "img": img_url,
                })
    loras.sort(key=lambda x: (x["model"], x["cat"], x["short"].lower()))

    models_list = []
    for folder_name, label in [("checkpoints", "Чекпоинт"), ("diffusion_models", "UNet / Диффузия")]:
        mdir = os.path.join(comfy_dir, "models", folder_name) if comfy_dir else ""
        if not (mdir and os.path.isdir(mdir)):
            continue
        for root, _, files in os.walk(mdir):
            for fname in sorted(files):
                if not (fname.lower().endswith(".safetensors") or fname.lower().endswith(".gguf")):
                    continue
                full_path = os.path.join(root, fname)
                rel_path = os.path.relpath(full_path, mdir)
                model, cat, short = infer_model_cat(rel_path, fname)
                s_tags, s_desc, s_base = read_sidecar_meta(full_path)
                if s_base and model == "Другая":
                    model = normalize_base_model(s_base) or model
                prev_path = find_preview(full_path)
                models_list.append({
                    "name": rel_path if rel_path != fname else fname,
                    "short": short,
                    "model": model,
                    "cat": cat if cat != "Без категории" else label,
                    "folder": folder_name,
                    "desc": s_desc or f"Модель из {folder_name}",
                    "tags": s_tags,
                    "img": f"/local_img?path={quote(prev_path)}" if prev_path else "",
                })

    custom_modes = []
    for pdir in [os.path.join(APP_DIR, "prompts"), os.path.expanduser("~/Desktop/Промпты_LLM")]:
        if not os.path.isdir(pdir):
            continue
        for idx, fname in enumerate(sorted(os.listdir(pdir))):
            if not fname.lower().endswith(".txt"):
                continue
            fpath = os.path.join(pdir, fname)
            if os.path.isfile(fpath):
                txt_content = open(fpath, encoding="utf-8", errors="replace").read().strip()
                if txt_content:
                    custom_modes.append({
                        "id": f"dir_{len(custom_modes)}_{idx}",
                        "name": os.path.splitext(fname)[0],
                        "sys": txt_content,
                        "source": "folder",
                    })

    return {"loras": loras, "models": models_list, "custom_modes": custom_modes}


def civitai_request(url, api_key=""):
    headers = {"User-Agent": "ComfyUI-Studio/1.0"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def parse_civitai_input(raw_url):
    raw_url = raw_url.strip()
    api_host = "civitai.red" if "civitai.red" in raw_url.lower() else "civitai.com"
    ver_m = re.search(r"modelVersionId=(\d+)", raw_url)
    mod_m = re.search(r"civitai\.(?:com|red)/models/(\d+)", raw_url, re.IGNORECASE)
    if not mod_m and raw_url.isdigit():
        return raw_url, (ver_m.group(1) if ver_m else None), api_host
    return (mod_m.group(1) if mod_m else None), (ver_m.group(1) if ver_m else None), api_host


def guess_civitai_cat(tags, name=""):
    text = " ".join(str(t).lower() for t in (tags or [])) + " " + str(name or "").lower()
    if any(k in text for k in ("turbo", "lightning", "lcm", "hyper", "dmd", "speed")):
        return "Уск"
    if any(k in text for k in ("lighting", "light", "shadow", "glow")):
        return "Свет"
    if any(k in text for k in ("style", "aesthetic", "art style", "artist")):
        return "Стиль"
    if any(k in text for k in ("pose", "concept", "action", "clothing", "outfit", "dress", "costume", "lingerie")):
        return "Сцена"
    return "Перс"


def model_prefix_from_base(base):
    b = (base or "").lower()
    if "anima" in b:
        return "AN"
    if "illustrious" in b:
        return "IL"
    if "krea" in b:
        return "K2"
    if "pony" in b:
        return "PN"
    if "flux" in b:
        return "FL"
    if "wan" in b:
        return "W2"
    if "sd 1.5" in b or "sd1.5" in b:
        return "SD15"
    return ""


def sanitize_title(name):
    s = re.sub(r"[^\w\s-]+", " ", str(name or ""), flags=re.UNICODE)
    s = re.sub(r"[\s_]+", " ", s.strip()).strip()
    return s[:56] or "civitai model"


def _pack_version(v, model_desc=""):
    files = v.get("files") or []
    pf = next((f for f in files if f.get("primary")), files[0] if files else None)
    if not pf:
        return None
    cover_url = ""
    for im in (v.get("images") or []):
        if im.get("type", "image") == "image" and im.get("url"):
            cover_url = im["url"]
            break
    return {
        "versionId": v.get("id"),
        "versionName": v.get("name", ""),
        "baseModel": v.get("baseModel", ""),
        "description": strip_html(v.get("description") or model_desc or ""),
        "trainedWords": v.get("trainedWords") or [],
        "coverUrl": cover_url,
        "fileName": pf.get("name", f"model_{v.get('id')}.safetensors"),
        "sizeKB": pf.get("sizeKB", 0),
        "downloadUrl": pf.get("downloadUrl") or v.get("downloadUrl"),
    }


def fetch_civitai_info(raw_url, api_key=""):
    model_id, ver_id, api_host = parse_civitai_input(raw_url)
    if not model_id and not ver_id:
        raise ValueError("Не удалось распознать ссылку или ID модели Civitai / Civitai Red")
    if not model_id and ver_id:
        ver_tmp = civitai_request(f"https://{api_host}/api/v1/model-versions/{ver_id}", api_key)
        model_id = ver_tmp.get("modelId")
    model_data = civitai_request(f"https://{api_host}/api/v1/models/{model_id}", api_key)
    model_desc = model_data.get("description") or ""
    packed_versions = []
    for v in (model_data.get("modelVersions") or []):
        pv = _pack_version(v, model_desc)
        if pv:
            packed_versions.append(pv)
    if not packed_versions:
        raise ValueError("У этой модели нет версий/файлов для скачивания")

    sel = next((v for v in packed_versions if str(v["versionId"]) == str(ver_id)), None) if ver_id else packed_versions[0]
    if not sel:
        sel = packed_versions[0]

    return {
        "modelId": model_data.get("id"),
        "name": model_data.get("name", ""),
        "cleanName": sanitize_title(model_data.get("name", "")),
        "suggestedCat": guess_civitai_cat(model_data.get("tags"), model_data.get("name", "")),
        "type": model_data.get("type", "LORA"),
        "versions": packed_versions,
        **sel,
    }


def download_civitai_worker(info, cfg):
    global DOWNLOAD_STATE
    try:
        comfy_dir = cfg.get("comfy_dir", "")
        if not comfy_dir or not os.path.isdir(os.path.join(comfy_dir, "models")):
            raise ValueError("Не указана корректная папка ComfyUI в настройках")

        mtype = (info.get("type") or "LORA").upper()
        sub = "checkpoints" if mtype == "CHECKPOINT" else "loras"
        target_dir = os.path.join(comfy_dir, "models", sub)
        os.makedirs(target_dir, exist_ok=True)

        prefix = model_prefix_from_base(info.get("baseModel", ""))
        cat_code = (info.get("chosenCat") or "Перс").strip()
        clean_base = sanitize_title(info.get("chosenName") or info.get("cleanName") or info.get("name") or os.path.splitext(info["fileName"])[0])
        if sub == "loras" and prefix and cat_code:
            safe_name = f"[{prefix}][{cat_code}] {clean_base}.safetensors"
        elif prefix:
            safe_name = f"[{prefix}] {clean_base}.safetensors"
        else:
            safe_name = f"{clean_base}.safetensors"
        dest_path = os.path.join(target_dir, safe_name)
        stem = os.path.splitext(dest_path)[0]

        api_key = cfg.get("civitai_api_key", "").strip()
        dl_url = info["downloadUrl"]
        if api_key and "token=" not in dl_url:
            sep = "&" if "?" in dl_url else "?"
            dl_url = f"{dl_url}{sep}token={urllib.parse.quote(api_key)}"

        req = urllib.request.Request(dl_url, headers={"User-Agent": "ComfyUI-Studio/1.0"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            total = int(resp.headers.get("Content-Length") or (info.get("sizeKB", 0) * 1024) or 0)
            done = 0
            tmp_path = dest_path + ".part"
            with open(tmp_path, "wb") as f:
                while True:
                    chunk = resp.read(1024 * 256)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    with DOWNLOAD_LOCK:
                        DOWNLOAD_STATE["progress"] = int(done * 100 / total) if total > 0 else 0
                        DOWNLOAD_STATE["status"] = f"Скачивание {safe_name}: {done // (1024*1024)} МБ" + (f" / {total // (1024*1024)} МБ" if total else "")
            os.replace(tmp_path, dest_path)

        # Save cover image
        if info.get("coverUrl"):
            try:
                with DOWNLOAD_LOCK:
                    DOWNLOAD_STATE["status"] = "Скачивание превью..."
                ireq = urllib.request.Request(info["coverUrl"], headers={"User-Agent": "ComfyUI-Studio/1.0"})
                with urllib.request.urlopen(ireq, timeout=20) as ir:
                    ctype = (ir.headers.get("Content-Type") or "").lower()
                    ext = ".png" if "png" in ctype else ".webp" if "webp" in ctype else ".jpg"
                    with open(stem + ext, "wb") as imf:
                        imf.write(ir.read())
            except Exception:
                pass

        # Save metadata sidecar
        meta = {
            "modelId": info.get("modelId"),
            "versionId": info.get("versionId"),
            "name": info.get("name"),
            "baseModel": info.get("baseModel"),
            "description": info.get("description"),
            "trainedWords": info.get("trainedWords") or [],
        }
        with open(stem + ".civitai.info", "w", encoding="utf-8") as mf:
            json.dump(meta, mf, ensure_ascii=False, indent=2)

        with DOWNLOAD_LOCK:
            DOWNLOAD_STATE["progress"] = 100
            DOWNLOAD_STATE["status"] = f"Готово: {safe_name} сохранён в models/{sub}/"
            DOWNLOAD_STATE["done"] = True
            DOWNLOAD_STATE["active"] = False
    except Exception as e:
        with DOWNLOAD_LOCK:
            DOWNLOAD_STATE["error"] = str(e)
            DOWNLOAD_STATE["status"] = "Ошибка скачивания"
            DOWNLOAD_STATE["active"] = False


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>ComfyUI Studio — Каталог, LLM и Civitai</title>
<style>
  :root {
    --bg: #0f1013; --surface: #16181d; --surface-2: #1d2027;
    --border: #282c36; --border-hover: #3d4352;
    --text: #f1f3f5; --text-2: #a0a8b8; --muted: #6c7484;
    --accent: #e09f3e; --accent-hover: #ebb054; --accent-ink: #121316;
    --ok: #3fb950; --err: #e5534b;
    --r-sm: 6px; --r-md: 10px; --r-lg: 12px;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: 'Inter', system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); line-height: 1.45; }
  :focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  header { position: sticky; top: 0; z-index: 20; background: var(--surface); border-bottom: 1px solid var(--border); padding: 12px 24px; }
  .top-row { display: flex; gap: 14px; flex-wrap: wrap; align-items: center; max-width: 1520px; margin: 0 auto; }
  .brand { display: flex; align-items: center; gap: 9px; margin-right: 6px; }
  .brand-mark { width: 10px; height: 10px; border-radius: 2px; background: var(--accent); }
  h1 { font-size: 15px; margin: 0; font-weight: 700; }
  .tabs { display: flex; gap: 2px; background: var(--bg); border: 1px solid var(--border); padding: 3px; border-radius: var(--r-md); flex-wrap: wrap; }
  .tab { padding: 6px 12px; border-radius: 7px; border: none; background: transparent; color: var(--text-2); cursor: pointer; font-weight: 600; font-size: 13px; }
  .tab:hover { color: var(--text); background: var(--surface-2); }
  .tab.active { background: var(--accent); color: var(--accent-ink); }
  input[type="search"], input[type="text"], input[type="password"], textarea, select {
    padding: 9px 12px; border-radius: var(--r-sm); border: 1px solid var(--border);
    background: var(--bg); color: var(--text); font-size: 13px; font-family: inherit; outline: none;
  }
  input:focus, textarea:focus, select:focus { border-color: var(--accent); }
  #q { flex: 1; min-width: 220px; }
  .filters { display: flex; gap: 6px; flex-wrap: wrap; max-width: 1520px; margin: 10px auto 0; align-items: center; }
  .pill { padding: 4px 10px; border-radius: var(--r-sm); border: 1px solid var(--border); background: var(--bg); color: var(--text-2); cursor: pointer; font-size: 12px; font-weight: 500; }
  .pill:hover { color: var(--text); border-color: var(--border-hover); }
  .pill.active { background: var(--surface-2); color: var(--accent); border-color: var(--accent); }
  main { max-width: 1520px; margin: 20px auto; padding: 0 24px 56px; }
  .count { font-size: 12px; color: var(--muted); margin-bottom: 14px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(290px, 1fr)); gap: 16px; }
  .card { background: var(--surface); border: 1px solid var(--border); border-radius: var(--r-lg); overflow: hidden; display: flex; flex-direction: column; }
  .card:hover { border-color: var(--border-hover); }
  .thumb-wrap { position: relative; width: 100%; aspect-ratio: 4/3; background: #0a0b0e; border-bottom: 1px solid var(--border); overflow: hidden; }
  .thumb { width: 100%; height: 100%; object-fit: cover; display: block; cursor: zoom-in; }
  .no-thumb { width: 100%; height: 100%; display: flex; align-items: center; justify-content: center; color: var(--muted); font-size: 12px; }
  .thumb-badges { position: absolute; top: 8px; left: 8px; display: flex; gap: 5px; pointer-events: none; }
  .badge { font-size: 11px; padding: 2px 7px; border-radius: 4px; font-weight: 600; background: rgba(15,16,19,0.88); color: var(--text); border: 1px solid var(--border-hover); }
  .badge.accent { color: var(--accent); border-color: rgba(224,159,62,0.45); }
  .badge.m-krea { background: rgba(22, 78, 42, 0.90); color: #7ef0a3; border-color: rgba(63, 185, 80, 0.65); }
  .badge.m-anima { background: rgba(78, 52, 16, 0.90); color: #f5c36c; border-color: rgba(224, 159, 62, 0.65); }
  .badge.m-illus { background: rgba(24, 52, 98, 0.90); color: #90beff; border-color: rgba(78, 140, 245, 0.65); }
  .badge.m-pony { background: rgba(66, 30, 92, 0.90); color: #d8b4fe; border-color: rgba(168, 85, 247, 0.65); }
  .badge.m-sd15 { background: rgba(18, 72, 70, 0.90); color: #74e8db; border-color: rgba(45, 212, 191, 0.65); }
  .body { padding: 13px 14px 14px; display: flex; flex-direction: column; gap: 8px; flex: 1; }
  .title { font-size: 14px; font-weight: 600; word-break: break-word; }
  .desc { font-size: 12.5px; color: var(--text-2); line-height: 1.42; }
  .tags { font-family: ui-monospace, monospace; font-size: 11.5px; background: var(--bg); padding: 8px 9px; border-radius: var(--r-sm); border: 1px solid var(--border); color: var(--text-2); word-break: break-word; max-height: 76px; overflow-y: auto; margin-top: auto; }
  .actions { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 2px; }
  button.copy { flex: 1; min-width: 70px; padding: 7px 10px; border-radius: var(--r-sm); border: 1px solid var(--border); background: var(--surface-2); color: var(--text); cursor: pointer; font-size: 12px; font-weight: 600; }
  button.copy.compact { flex: 0 0 auto; align-self: flex-start; padding: 6px 12px; }
  button.copy:hover { border-color: var(--border-hover); background: #252933; }
  button.copy.ok { background: #162c1c; border-color: var(--ok); color: #8be99c; }
  button.primary { padding: 9px 18px; border-radius: var(--r-sm); border: none; cursor: pointer; font-weight: 700; font-size: 13.5px; background: var(--accent); color: var(--accent-ink); }
  button.primary:hover { background: var(--accent-hover); }
  button.primary:disabled { opacity: 0.55; cursor: wait; }
  .studio { display: grid; grid-template-columns: 1.08fr 0.92fr; gap: 18px; align-items: start; }
  @media (max-width: 960px) { .studio { grid-template-columns: 1fr; } }
  .panel { background: var(--surface); border: 1px solid var(--border); border-radius: var(--r-lg); padding: 18px; }
  .panel-title { font-size: 13.5px; font-weight: 700; margin: 0 0 14px; display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; padding-bottom: 10px; border-bottom: 1px solid var(--border); }
  .status-dot { font-size: 11.5px; padding: 3px 9px; border-radius: var(--r-sm); background: var(--bg); border: 1px solid var(--border); color: var(--text-2); }
  .mode-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; margin-bottom: 12px; }
  @media (max-width: 600px) { .mode-grid { grid-template-columns: 1fr; } }
  .mode-btn { padding: 9px 10px; border-radius: var(--r-sm); border: 1px solid var(--border); background: var(--bg); color: var(--muted); cursor: pointer; text-align: left; }
  .mode-btn strong { display: block; color: var(--text); font-size: 12.5px; margin-bottom: 2px; }
  .mode-btn span { font-size: 11px; }
  .mode-btn.active { border-color: var(--accent); background: var(--surface-2); }
  .mode-btn.active strong { color: var(--accent); }
  .lora-search-list { max-height: 220px; overflow-y: auto; border: 1px solid var(--border); border-radius: var(--r-sm); background: var(--bg); margin-top: 4px; display: none; }
  .lora-search-list.open { display: block; }
  .lora-opt { padding: 8px 10px; cursor: pointer; font-size: 12.5px; border-bottom: 1px solid var(--border); display: flex; align-items: center; gap: 10px; }
  .lora-opt:hover { background: var(--surface-2); }
  .lora-opt img { width: 34px; height: 34px; object-fit: cover; border-radius: 4px; flex-shrink: 0; }
  .picked-grid { display: flex; gap: 6px; flex-wrap: wrap; margin: 10px 0; }
  .picked-chip { display: inline-flex; align-items: center; gap: 7px; padding: 4px 9px 4px 4px; border-radius: var(--r-sm); background: var(--surface-2); border: 1px solid var(--accent); font-size: 12px; cursor: pointer; }
  .picked-chip img { width: 24px; height: 24px; object-fit: cover; border-radius: 4px; }
  .progress-bar { height: 8px; border-radius: 4px; background: var(--bg); border: 1px solid var(--border); overflow: hidden; margin: 10px 0; }
  .progress-fill { height: 100%; background: var(--accent); width: 0%; transition: width 0.2s ease; }
  .lightbox { position: fixed; inset: 0; z-index: 100; background: rgba(10,11,14,0.92); display: none; align-items: center; justify-content: center; padding: 24px; cursor: zoom-out; }
  .lightbox.open { display: flex; }
  .lightbox img { max-width: 92vw; max-height: 92vh; object-fit: contain; border-radius: var(--r-md); border: 1px solid var(--border); }
</style>
</head>
<body>
<header>
  <div class="top-row">
    <div class="brand"><div class="brand-mark"></div><h1>ComfyUI Studio</h1></div>
    <div class="tabs">
      <button class="tab active" id="tab-loras" onclick="setTab('loras')">LoRA (<span id="lc">0</span>)</button>
      <button class="tab" id="tab-models" onclick="setTab('models')">Модели (<span id="mc">0</span>)</button>
      <button class="tab" id="tab-gallery" onclick="setTab('gallery')">Галерея</button>
      <button class="tab" id="tab-civitai" onclick="setTab('civitai')">Скачать с Civitai</button>
      <button class="tab" id="tab-gen" onclick="setTab('gen')">Генератор LLM</button>
      <button class="tab" id="tab-settings" onclick="setTab('settings')">Настройки</button>
    </div>
    <input type="search" id="q" placeholder="Поиск по имени, описанию или тегам (/)..." oninput="render()">
    <button class="pill" onclick="rescanServer()" title="Пересканировать папку ComfyUI">Обновить</button>
    <a href="http://127.0.0.1:8188" target="_blank" class="status-dot" id="hdr-comfy-status" style="text-decoration:none" title="Открыть ComfyUI">ComfyUI: ...</a>
    <span class="status-dot" id="hdr-llm-status">LLM: ...</span>
  </div>
  <div class="filters" id="filters"></div>
</header>
<main>
  <div class="count" id="count"></div>
  <div id="content"></div>
</main>
<div class="lightbox" id="lb" onclick="if(event.target===this)this.classList.remove('open')">
  <div style="display:flex;gap:18px;max-width:94vw;max-height:92vh;align-items:stretch;flex-wrap:wrap;justify-content:center">
    <img id="lb-img" src="" alt="" style="max-width:68vw;max-height:90vh;object-fit:contain;border-radius:10px;border:1px solid var(--border)">
    <div id="lb-meta" class="panel" style="width:400px;max-height:90vh;overflow-y:auto;display:none;flex-direction:column;gap:8px">
      <div class="panel-title"><span>Параметры генерации</span><button class="pill" onclick="document.getElementById('lb').classList.remove('open')">Закрыть</button></div>
      <div id="lb-info" style="font-size:12px;color:var(--text-2);display:flex;flex-direction:column;gap:4px"></div>
      <div style="font-size:12px;color:var(--text-2);margin-top:4px">Positive Prompt:</div>
      <div id="lb-pos" class="tags" style="max-height:220px;margin-top:0"></div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button class="copy compact" onclick="copyText(document.getElementById('lb-pos').textContent, this)">Копировать Positive</button>
        <button class="copy compact" id="lb-vision-btn" onclick="visionInspectCurrent()">Распознать через LLM</button>
      </div>
      <div style="font-size:12px;color:var(--text-2);margin-top:4px">Negative Prompt:</div>
      <div id="lb-neg" class="tags" style="max-height:110px;margin-top:0"></div>
      <button class="copy compact" onclick="copyText(document.getElementById('lb-neg').textContent, this)">Копировать Negative</button>
    </div>
  </div>
</div>
<script>
let DATA = {loras: [], models: [], custom_modes: []};
let CFG = {comfy_dir: '', civitai_api_key: '', ollama_url: 'http://127.0.0.1:11434'};
let tab = 'loras';
let modelFilter = 'Все';
let catFilter = 'Все';
let genMode = 'anima_nd';
let pickedLoras = [];
let activeLlmModel = 'huihui_ai/gemma-4-abliterated:12b';
let genHistory = JSON.parse(localStorage.getItem('comfy_llm_history') || '[]');
let browserModes = JSON.parse(localStorage.getItem('comfy_llm_custom_modes') || '[]');
let galLimit = 180;
let civitaiPreview = null;
let GAL = {items: [], total: 0, dates: ['Все'], models: ['Все']};
let galScope = 'recent';
let galDate = 'Все';
let galModel = 'Все';
let COMFY_ACTIVE = { model: '', family: '', loras: [] };
let manualModePicked = false;

const NEG_DEFAULTS = {
  danbooru: 'worst quality, low quality, score_1, score_2, score_3, bad anatomy, bad hands, extra fingers, missing fingers, deformed, blurry, watermark, signature, jpeg artifacts',
  anima_nd: 'worst quality, low quality, score_1, score_2, score_3, bad anatomy, bad hands, extra fingers, missing fingers, deformed, blurry, watermark, signature, jpeg artifacts',
  krea2: ''
};
const MOOD_PRESETS = [
  ['Ночь / Луна', 'ночью под лунным светом, контровой свет'],
  ['Свечи', 'в тёмной комнате при свете тёплых свечей'],
  ['Неон / Дождь', 'ночной город, дождь, неоновое освещение'],
  ['Чёрный фон', 'чистый чёрный студийный фон, контрастный контровой свет'],
  ['Закат', 'на закате, тёплый золотой свет'],
  ['1 девушка', 'одна девушка, смотрит в камеру'],
  ['Пара (1+1)', 'девушка и мужчина вместе, тесная близость']
];
const BAD_TAGS = new Set(['long neck', 'round ears', 'animated', 'erokumi', 'bad anatomy', 'worst quality', 'low quality', 'contralight']);

function esc(s) { return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }
function modelBadgeCls(m) {
  const s = String(m || '').toLowerCase();
  if (s.includes('krea')) return 'm-krea';
  if (s.includes('anima')) return 'm-anima';
  if (s.includes('illus')) return 'm-illus';
  if (s.includes('pony')) return 'm-pony';
  if (s.includes('sd 1.5') || s.includes('sd15')) return 'm-sd15';
  return 'accent';
}
function copyText(txt, btn) {
  navigator.clipboard.writeText(txt);
  const old = btn.textContent; btn.textContent = 'Скопировано'; btn.classList.add('ok');
  setTimeout(() => { btn.textContent = old; btn.classList.remove('ok'); }, 1100);
}
function getCustomModes() { return [...(DATA.custom_modes || []), ...browserModes]; }

async function checkServices() {
  const cEl = document.getElementById('hdr-comfy-status');
  const lEl = document.getElementById('hdr-llm-status');
  try {
    const r = await fetch('/api/status');
    if (r.ok) {
      const s = await r.json();
      if (cEl) {
        cEl.textContent = s.comfy ? 'ComfyUI онлайн' : 'ComfyUI выкл';
        cEl.style.borderColor = s.comfy ? 'var(--ok)' : 'var(--border)';
        cEl.style.color = s.comfy ? 'var(--ok)' : 'var(--muted)';
      }
      if (lEl) {
        lEl.textContent = s.llm ? 'LLM онлайн' : 'LLM выкл';
        lEl.style.borderColor = s.llm ? 'var(--ok)' : 'var(--err)';
        lEl.style.color = s.llm ? 'var(--ok)' : 'var(--err)';
      }
      if (s.active_model) {
        COMFY_ACTIVE = { model: s.active_model, family: s.active_family || '', loras: s.active_loras || [] };
        if (!manualModePicked) {
          if (COMFY_ACTIVE.family === 'Krea 2') genMode = 'krea2';
          else if (COMFY_ACTIVE.family === 'Anima') genMode = 'anima_nd';
          else if (COMFY_ACTIVE.family === 'Illustrious' || COMFY_ACTIVE.family === 'Pony') genMode = 'danbooru';
        }
        const badgeEl = document.getElementById('comfy-active-badge');
        if (badgeEl) badgeEl.innerHTML = `В ComfyUI: <span class="badge ${modelBadgeCls(COMFY_ACTIVE.family)}">${esc(COMFY_ACTIVE.family || 'Модель')}</span> <b>${esc(COMFY_ACTIVE.model)}</b>`;
      }
    }
  } catch (e) {}
}

async function loadInitial() {
  const [dRes, cRes] = await Promise.all([fetch('/api/data'), fetch('/api/config')]);
  DATA = await dRes.json();
  CFG = await cRes.json();
  document.getElementById('lc').textContent = DATA.loras.length;
  document.getElementById('mc').textContent = DATA.models.length;
  renderFilters();
  render();
  checkServices();
  setInterval(checkServices, 15000);
}

async function rescanServer() {
  const r = await fetch('/api/data');
  DATA = await r.json();
  document.getElementById('lc').textContent = DATA.loras.length;
  document.getElementById('mc').textContent = DATA.models.length;
  renderFilters();
  render();
  checkServices();
}

async function loadGallery() {
  const r = await fetch(`/api/gallery?scope=${encodeURIComponent(galScope)}&date=${encodeURIComponent(galDate)}&model=${encodeURIComponent(galModel)}&limit=${galLimit}`);
  GAL = await r.json();
  renderFilters();
  render();
}

function showMetaInLb(m) {
  const infoEl = document.getElementById('lb-info');
  const rows = [];
  if (m.model) rows.push(`<div><b>Модель:</b> ${esc(m.model)}</div>`);
  if (m.loras && m.loras.length) rows.push(`<div><b>LoRA:</b> ${esc(m.loras.join(', '))}</div>`);
  const params = [m.steps ? `Steps: ${m.steps}` : '', m.cfg ? `CFG: ${m.cfg}` : '', m.sampler || '', m.size || '', m.seed ? `Seed: ${m.seed}` : ''].filter(Boolean);
  if (params.length) rows.push(`<div><b>Настройки:</b> ${esc(params.join(' · '))}</div>`);
  infoEl.innerHTML = rows.join('') || '<div style="color:var(--muted)">Метаданные не найдены (можно распознать через LLM)</div>';
  document.getElementById('lb-pos').textContent = m.positive || '(промпт не найден — нажми «Распознать через LLM»)';
  document.getElementById('lb-neg').textContent = m.negative || '—';
}

async function openGalleryMeta(url, rel) {
  document.getElementById('lb-img').src = url;
  const metaBox = document.getElementById('lb-meta');
  metaBox.style.display = 'flex';
  document.getElementById('lb-info').innerHTML = '';
  document.getElementById('lb-pos').textContent = 'Чтение PNG...';
  document.getElementById('lb-neg').textContent = '';
  document.getElementById('lb').classList.add('open');
  const r = await fetch('/api/gallery/meta?rel=' + encodeURIComponent(rel));
  showMetaInLb(await r.json());
}

async function inspectExternalFile(input) {
  const f = input.files && input.files[0];
  if (!f) return;
  const reader = new FileReader();
  reader.onload = async () => {
    const dataUrl = String(reader.result || '');
    const b64 = dataUrl.split(',')[1] || '';
    document.getElementById('lb-img').src = dataUrl;
    document.getElementById('lb-meta').style.display = 'flex';
    document.getElementById('lb-info').innerHTML = '';
    document.getElementById('lb-pos').textContent = 'Чтение метаданных файла...';
    document.getElementById('lb-neg').textContent = '';
    document.getElementById('lb').classList.add('open');
    const r = await fetch('/api/inspect_image', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({b64, name: f.name})});
    showMetaInLb(await r.json());
    input.value = '';
  };
  reader.readAsDataURL(f);
}

async function visionInspectCurrent() {
  const img = document.getElementById('lb-img');
  const btn = document.getElementById('lb-vision-btn');
  const posEl = document.getElementById('lb-pos');
  if (!img || !img.src) return;
  btn.disabled = true;
  btn.textContent = 'Анализ LLM...';
  posEl.textContent = 'Отправляю картинку в локальную LLM (Gemma 4 Vision)...';
  try {
    const c = document.createElement('canvas');
    const maxSide = 896;
    const scale = Math.min(1, maxSide / Math.max(img.naturalWidth || 896, img.naturalHeight || 896));
    c.width = Math.round((img.naturalWidth || 512) * scale);
    c.height = Math.round((img.naturalHeight || 512) * scale);
    c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
    const b64 = c.toDataURL('image/jpeg', 0.88).split(',')[1];
    const payload = {
      model: activeLlmModel,
      stream: false,
      keep_alive: '60s',
      options: { temperature: 0.4, num_predict: 200 },
      messages: [{
        role: 'user',
        content: 'Describe this image as a Stable Diffusion prompt in English (Danbooru comma-separated tags: subject count, appearance, outfit, pose, expression, background, lighting, style). Output ONLY the tags.',
        images: [b64]
      }]
    };
    if (/gemma-4|anima-sfw|qwen3|deepseek-r1|think/i.test(activeLlmModel)) payload.think = false;
    const r = await fetch((CFG.ollama_url || 'http://127.0.0.1:11434') + '/api/chat', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(payload)});
    const d = await r.json();
    if (!r.ok || d.error) throw new Error(d.error || ('HTTP ' + r.status));
    posEl.textContent = ((d.message && (d.message.content || d.message.thinking)) || '').trim();
  } catch (e) {
    posEl.textContent = 'Ошибка LLM Vision: ' + e.message + ' (проверь, что Ollama запущена)';
  } finally {
    btn.disabled = false;
    btn.textContent = 'Распознать через LLM';
  }
}

async function favGalleryItem(rel, btn) {
  const r = await fetch('/api/gallery/favorite', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({rel})});
  const d = await r.json();
  if (d.ok) { btn.textContent = '★ В избранном'; btn.classList.add('ok'); }
}

async function delGalleryItem(rel, btn) {
  const r = await fetch('/api/gallery/delete', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({rel})});
  const d = await r.json();
  if (d.ok) await loadGallery();
}

function setTab(t) {
  tab = t;
  document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
  document.getElementById('tab-' + t).classList.add('active');
  document.getElementById('q').style.display = (t === 'loras' || t === 'models' || t === 'gallery') ? '' : 'none';
  if (t === 'gallery') { loadGallery(); return; }
  renderFilters();
  render();
  if (t === 'gen') checkOllama();
}

function resetFilters() {
  modelFilter = 'Все'; catFilter = 'Все'; document.getElementById('q').value = '';
  renderFilters(); render();
}

function renderFilters() {
  const el = document.getElementById('filters');
  if (tab === 'loras') {
    const models = ['Все', ...new Set(DATA.loras.map(x => x.model))];
    const cats = ['Все', ...new Set(DATA.loras.map(x => x.cat))];
    el.innerHTML =
      models.map(m => `<button class="pill ${modelFilter===m?'active':''}" onclick="modelFilter='${esc(m)}';renderFilters();render()">${m==='Все'?'Все модели':esc(m)}</button>`).join('') +
      '<span style="width:1px;height:16px;background:var(--border);margin:0 4px"></span>' +
      cats.map(c => `<button class="pill ${catFilter===c?'active':''}" onclick="catFilter='${esc(c)}';renderFilters();render()">${esc(c)}</button>`).join('') +
      '<button class="pill" onclick="resetFilters()" style="margin-left:auto">Сбросить</button>';
  } else if (tab === 'models') {
    const mTypes = ['Все', ...new Set(DATA.models.map(x => x.model))];
    el.innerHTML = mTypes.map(m => `<button class="pill ${modelFilter===m?'active':''}" onclick="modelFilter='${esc(m)}';renderFilters();render()">${esc(m)}</button>`).join('') +
      '<button class="pill" onclick="resetFilters()" style="margin-left:auto">Сбросить</button>';
  } else if (tab === 'gallery') {
    el.innerHTML =
      [['recent', 'Свежие'], ['favorites', '★ Избранное'], ['forge', 'Forge и Neo'], ['archive', 'Архив ComfyUI']].map(([sc, lbl]) =>
        `<button class="pill ${galScope===sc?'active':''}" onclick="galScope='${sc}';galDate='Все';galModel='Все';galLimit=180;loadGallery()">${lbl}</button>`
      ).join('') +
      `<select style="padding:4px 8px;font-size:12px" onchange="galDate=this.value;galLimit=180;loadGallery()">${(GAL.dates||['Все']).map(d=>`<option value="${esc(d)}" ${d===galDate?'selected':''}>Дата: ${esc(d)}</option>`).join('')}</select>` +
      `<select style="padding:4px 8px;font-size:12px" onchange="galModel=this.value;galLimit=180;loadGallery()">${(GAL.models||['Все']).map(m=>`<option value="${esc(m)}" ${m===galModel?'selected':''}>Папка: ${esc(m)}</option>`).join('')}</select>` +
      `<input type="file" id="ext-img-input" accept="image/*" style="display:none" onchange="inspectExternalFile(this)">` +
      `<button class="pill" style="margin-left:auto;border-color:var(--accent);color:var(--accent)" onclick="document.getElementById('ext-img-input').click()">Разобрать чужую картинку</button>`;
  } else {
    el.innerHTML = '';
  }
}

async function fetchCivitaiMeta() {
  const url = document.getElementById('civ-url').value.trim();
  const st = document.getElementById('civ-status');
  if (!url) return;
  st.textContent = 'Запрос к Civitai...';
  try {
    const r = await fetch('/api/civitai/fetch', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({url})});
    const d = await r.json();
    if (!r.ok || d.error) throw new Error(d.error || 'Ошибка');
    civitaiPreview = d;
    st.textContent = 'Найдено!';
    render();
  } catch (e) {
    st.textContent = 'Ошибка: ' + e.message;
  }
}

function selectCivitaiVersion(verId) {
  if (!civitaiPreview || !civitaiPreview.versions) return;
  const v = civitaiPreview.versions.find(x => String(x.versionId) === String(verId));
  if (!v) return;
  civitaiPreview = { ...civitaiPreview, ...v };
  render();
}

async function startCivitaiDownload() {
  if (!civitaiPreview) return;
  const btn = document.getElementById('civ-dl-btn');
  const st = document.getElementById('civ-dl-status');
  const fill = document.getElementById('civ-fill');
  const catEl = document.getElementById('civ-cat');
  const nameEl = document.getElementById('civ-name');
  const payload = {
    ...civitaiPreview,
    chosenCat: catEl ? catEl.value : (civitaiPreview.suggestedCat || 'Перс'),
    chosenName: nameEl ? nameEl.value.trim() : (civitaiPreview.cleanName || civitaiPreview.name)
  };
  btn.disabled = true;
  const r = await fetch('/api/civitai/download', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(payload)});
  const res = await r.json();
  if (!r.ok || res.error) { st.textContent = 'Ошибка: ' + (res.error || ''); btn.disabled = false; return; }
  const timer = setInterval(async () => {
    const sr = await fetch('/api/civitai/status');
    const sd = await sr.json();
    st.textContent = sd.status || '';
    if (fill) fill.style.width = (sd.progress || 0) + '%';
    if (!sd.active) {
      clearInterval(timer);
      btn.disabled = false;
      if (sd.error) st.textContent = 'Ошибка: ' + sd.error;
      if (sd.done) await rescanServer();
    }
  }, 600);
}

async function saveSettingsForm() {
  const comfy_dir = document.getElementById('cfg-comfy').value.trim();
  const civitai_api_key = document.getElementById('cfg-civkey').value.trim();
  const ollama_url = document.getElementById('cfg-ollama').value.trim();
  const r = await fetch('/api/config', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({comfy_dir, civitai_api_key, ollama_url})});
  CFG = await r.json();
  await rescanServer();
  document.getElementById('cfg-status').textContent = 'Сохранено и пересканировано!';
}

function sendToGen(idx) {
  if (!pickedLoras.includes(idx)) pickedLoras.push(idx);
  const m = DATA.loras[idx].model;
  if (m === 'Krea 2') genMode = 'krea2';
  else if (m === 'Anima') genMode = 'anima_nd';
  else genMode = 'danbooru';
  setTab('gen');
}

function setGenMode(m) { manualModePicked = true; genMode = m; render(); checkOllama(); }
function filterGenLoras() {
  const q = (document.getElementById('gen-lora-q').value || '').trim().toLowerCase();
  const listEl = document.getElementById('gen-lora-list');
  const matches = DATA.loras.filter(x => !q || (x.name + ' ' + x.desc + ' ' + x.tags).toLowerCase().includes(q)).slice(0, 30);
  listEl.innerHTML = matches.map(x => {
    const idx = DATA.loras.indexOf(x);
    return `<div class="lora-opt" onclick="pickLora(${idx})">${x.img ? `<img src="${x.img}" alt="">` : ''}<div style="flex:1;min-width:0"><div style="font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(x.name)}</div><div style="color:var(--muted);font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(x.desc)}</div></div></div>`;
  }).join('') || '<div class="lora-opt" style="color:var(--muted)">Ничего не найдено</div>';
  listEl.classList.add('open');
}
function pickLora(idx) {
  if (!pickedLoras.includes(idx)) pickedLoras.push(idx);
  const m = DATA.loras[idx].model;
  if (!manualModePicked) {
    if (m === 'Krea 2') genMode = 'krea2';
    else if (m === 'Anima') genMode = 'anima_nd';
    else if (m === 'Illustrious' || m === 'Pony') genMode = 'danbooru';
    render(); checkOllama();
    return;
  }
  document.getElementById('gen-lora-q').value = '';
  document.getElementById('gen-lora-list').classList.remove('open');
  renderPickedLoras();
}
function removePickedLora(idx) { pickedLoras = pickedLoras.filter(i => i !== idx); renderPickedLoras(); }
function renderPickedLoras() {
  const el = document.getElementById('gen-picked');
  if (!el) return;
  el.innerHTML = pickedLoras.map(i => `<div class="picked-chip" onclick="removePickedLora(${i})">${DATA.loras[i].img ? `<img src="${DATA.loras[i].img}" alt="">` : ''}<span>${esc(DATA.loras[i].short)}</span><span style="color:var(--err);font-weight:700">×</span></div>`).join('');
}
function appendMood(txt) {
  const el = document.getElementById('gen-idea');
  if (!el) return;
  el.value = el.value.trim() ? (el.value.trim() + ', ' + txt) : txt;
  el.focus();
}
function loadTxtModes(input) {
  const files = Array.from(input.files || []);
  if (!files.length) return;
  let pending = files.length;
  for (const f of files) {
    const reader = new FileReader();
    reader.onload = () => {
      const txt = String(reader.result || '').trim();
      if (txt) {
        const name = f.name.replace(/\\.txt$/i, '');
        const id = 'usr_' + Date.now() + '_' + Math.random().toString(36).slice(2, 6);
        browserModes = browserModes.filter(m => m.name !== name);
        browserModes.push({ id, name, sys: txt, source: 'browser' });
        localStorage.setItem('comfy_llm_custom_modes', JSON.stringify(browserModes));
        genMode = id;
      }
      if (--pending === 0) { input.value = ''; render(); checkOllama(); }
    };
    reader.readAsText(f, 'UTF-8');
  }
}
function removeBrowserMode(e, id) {
  e.stopPropagation();
  browserModes = browserModes.filter(m => m.id !== id);
  localStorage.setItem('comfy_llm_custom_modes', JSON.stringify(browserModes));
  if (genMode === id) genMode = 'anima_nd';
  render(); checkOllama();
}

async function checkOllama() {
  const lEl = document.getElementById('hdr-llm-status');
  const sel = document.getElementById('llm-model-select');
  try {
    const r = await fetch((CFG.ollama_url || 'http://127.0.0.1:11434') + '/api/tags');
    if (r.ok) {
      const d = await r.json();
      const installed = (d.models || []).map(m => m.name);
      if (sel && installed.length) {
        if (!installed.includes(activeLlmModel)) activeLlmModel = installed[0];
        sel.innerHTML = installed.map(n => `<option value="${esc(n)}" ${n===activeLlmModel?'selected':''}>${esc(n)}</option>`).join('');
      }
      if (lEl) { lEl.textContent = 'LLM онлайн'; lEl.style.borderColor = 'var(--ok)'; lEl.style.color = 'var(--ok)'; }
      return;
    }
  } catch (e) {}
  if (lEl) { lEl.textContent = 'LLM выкл'; lEl.style.borderColor = 'var(--err)'; lEl.style.color = 'var(--err)'; }
}

function cleanDanbooru(raw) {
  const parts = raw.split(',').map(t => t.trim().replace(/[.,;:!]+$/g, '')).filter(Boolean);
  const seen = new Set(); const out = [];
  for (const p of parts) { const lp = p.toLowerCase(); if (!BAD_TAGS.has(lp) && !seen.has(lp)) { seen.add(lp); out.push(p); } }
  return out.join(', ');
}

async function runLlmGen() {
  const ideaEl = document.getElementById('gen-idea');
  const idea = ideaEl.value.trim();
  if (!idea) { ideaEl.focus(); return; }
  const status = document.getElementById('gen-status');
  const out = document.getElementById('gen-out');
  const neg = document.getElementById('gen-neg');
  const btn = document.getElementById('gen-btn');
  const loraTags = pickedLoras.map(i => DATA.loras[i].tags).filter(Boolean).join(', ');
  const loraContext = pickedLoras.map(i => `${DATA.loras[i].desc} (trigger tags: ${DATA.loras[i].tags || 'none'})`).join(' | ');
  const customMode = getCustomModes().find(m => m.id === genMode);
  let sys = '', ex1u = '', ex1a = '', ex2u = '', ex2a = '';
  if (customMode) {
    sys = customMode.sys + '\\n\\nStrictly output ONLY the final English prompt (no meta-instructions, no explanations, no Chinese or Cyrillic).';
  } else if (genMode === 'danbooru') {
    sys = 'You are an expert Stable Diffusion Danbooru prompt engineer. Translate the Russian idea into STRICTLY ENGLISH short Danbooru tags (18-28 tags, comma-separated). ALWAYS start with "masterpiece, best quality, very aesthetic". NEVER output Chinese or Cyrillic. ONLY use trigger tags listed under "trigger tags:".';
    ex1u = 'Контекст LoRA: Персонаж Сэйбер (trigger tags: saber, blonde hair, green eyes) | Идея: Сэйбер ночью на балконе';
    ex1a = 'masterpiece, best quality, very aesthetic, 1girl, solo, saber, blonde hair, green eyes, black dress, balcony, night, moonlight, rim lighting, depth of field';
  } else if (genMode === 'anima_nd') {
    sys = 'You are a professional image enhancement assistant for Anima. Expand the user Russian idea into a rich English description (100-150 words). Style: anime screenshot by default. Describe lighting, camera angle, outfit, pose, expression, environment. Never translate text in quotes "". Output ONLY the final English prompt.';
  } else {
    sys = 'You are an expert photorealistic 35mm photography prompt writer for Krea 2 Turbo. STRICTLY ENGLISH ONLY. Write ONE vivid paragraph (3-4 sentences) describing subject, pose, outfit, lighting, environment, and lens.';
  }
  const msgs = [{ role: 'system', content: sys }];
  if (ex1u) msgs.push({ role: 'user', content: ex1u }, { role: 'assistant', content: ex1a });
  if (ex2u) msgs.push({ role: 'user', content: ex2u }, { role: 'assistant', content: ex2a });
  const modelCtx = COMFY_ACTIVE.model ? `Активная модель в ComfyUI: ${COMFY_ACTIVE.model} (${COMFY_ACTIVE.family})` : '';
  const fullCtx = [modelCtx, loraContext ? ('Контекст LoRA: ' + loraContext) : ''].filter(Boolean).join(' | ');
  msgs.push({ role: 'user', content: (fullCtx ? fullCtx + ' | ' : '') + 'Идея: ' + idea });

  btn.disabled = true; status.textContent = `Генерирую (${activeLlmModel})...`;
  try {
    const payload = { model: activeLlmModel, stream: false, keep_alive: '60s', options: { temperature: 0.65, top_p: 0.9, repeat_penalty: 1.15, num_predict: 260 }, messages: msgs };
    if (/gemma-4|anima-sfw|qwen3|deepseek-r1|think/i.test(activeLlmModel)) payload.think = false;
    const res = await fetch((CFG.ollama_url || 'http://127.0.0.1:11434') + '/api/chat', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload) });
    const data = await res.json();
    if (!res.ok || data.error) throw new Error(data.error || ('HTTP ' + res.status));
    let txt = ((data.message && (data.message.content || data.message.thinking)) || '').replace(/[^ -~]+/g, ' ').replace(/\\s+/g, ' ').trim();
    if (genMode === 'danbooru') txt = cleanDanbooru(txt);
    if (loraTags) {
      const missing = loraTags.split(',').map(t => t.trim()).filter(t => t && !txt.toLowerCase().includes(t.toLowerCase()));
      if (missing.length) txt = genMode === 'danbooru' ? cleanDanbooru(txt + ', ' + missing.join(', ')) : (missing.join(', ') + '. ' + txt);
    }
    const negVal = (genMode in NEG_DEFAULTS) ? NEG_DEFAULTS[genMode] : NEG_DEFAULTS.anima_nd;
    out.value = txt; neg.value = negVal; status.textContent = 'Готово';
    genHistory.unshift({ mode: genMode, idea, text: txt, neg: negVal });
    genHistory = genHistory.slice(0, 5);
    localStorage.setItem('comfy_llm_history', JSON.stringify(genHistory));
    renderHistory();
  } catch (e) { status.textContent = 'Ошибка Ollama: ' + e.message; checkOllama(); }
  finally { btn.disabled = false; }
}

function loadHistory(i) {
  const h = genHistory[i]; if (!h) return;
  genMode = h.mode; render(); checkOllama();
  document.getElementById('gen-idea').value = h.idea;
  document.getElementById('gen-out').value = h.text;
  document.getElementById('gen-neg').value = h.neg || '';
}
function renderHistory() {
  const el = document.getElementById('gen-history');
  if (!el || !genHistory.length) { if (el) el.innerHTML = ''; return; }
  el.innerHTML = '<div style="font-size:12px;color:var(--muted);margin:14px 0 6px">История:</div>' +
    genHistory.map((h, i) => `<div class="pill" style="display:inline-block;margin:0 6px 6px 0" onclick="loadHistory(${i})">${esc(h.idea.slice(0, 48))}</div>`).join('');
}

function render() {
  const q = document.getElementById('q').value.trim().toLowerCase();
  const out = document.getElementById('content');
  if (tab === 'loras') {
    const list = DATA.loras.filter(x =>
      (modelFilter === 'Все' || x.model === modelFilter) &&
      (catFilter === 'Все' || x.cat === catFilter) &&
      (!q || (x.name + ' ' + x.desc + ' ' + x.tags + ' ' + x.model + ' ' + x.cat).toLowerCase().includes(q))
    );
    document.getElementById('count').textContent = `Показано LoRA: ${list.length} из ${DATA.loras.length}`;
    out.className = 'grid';
    out.innerHTML = list.map(x => {
      const idx = DATA.loras.indexOf(x);
      return `<div class="card"><div class="thumb-wrap">${x.img ? `<img class="thumb" loading="lazy" src="${x.img}" alt="" onclick="openLb('${x.img}')">` : `<div class="no-thumb">Нет превью</div>`}<div class="thumb-badges"><span class="badge ${modelBadgeCls(x.model)}">${esc(x.model)}</span><span class="badge">${esc(x.cat)}</span></div></div><div class="body"><div class="title">${esc(x.short)}</div><div class="desc">${esc(x.desc)}</div><div class="tags">${esc(x.tags_display)}</div><div class="actions">${x.tags ? `<button class="copy" onclick="copyText(DATA.loras[${idx}].tags, this)">Теги</button>` : ''}<button class="copy" onclick="copyText(DATA.loras[${idx}].name, this)">Имя</button><button class="copy" onclick="sendToGen(${idx})">В LLM</button></div></div></div>`;
    }).join('');
  } else if (tab === 'models') {
    const list = DATA.models.filter(x =>
      (modelFilter === 'Все' || x.model === modelFilter) &&
      (!q || (x.name + ' ' + x.desc + ' ' + x.folder + ' ' + (x.tags || '')).toLowerCase().includes(q))
    );
    document.getElementById('count').textContent = `Показано моделей: ${list.length} из ${DATA.models.length}`;
    out.className = 'grid';
    out.innerHTML = list.map(x => {
      const idx = DATA.models.indexOf(x);
      return `<div class="card"><div class="thumb-wrap">${x.img ? `<img class="thumb" loading="lazy" src="${x.img}" alt="" onclick="openLb('${x.img}')">` : `<div class="no-thumb">Нет превью</div>`}<div class="thumb-badges"><span class="badge ${modelBadgeCls(x.model)}">${esc(x.model)}</span><span class="badge">${esc(x.cat)}</span></div></div><div class="body"><div class="title">${esc(x.short)}</div><div class="desc">${esc(x.desc)}</div>${x.tags ? `<div class="tags">${esc(x.tags)}</div>` : ''}<div class="actions">${x.tags ? `<button class="copy" onclick="copyText(DATA.models[${idx}].tags, this)">Теги</button>` : ''}<button class="copy" onclick="copyText(DATA.models[${idx}].name, this)">Имя</button></div></div></div>`;
    }).join('');
  } else if (tab === 'gallery') {
    const list = (GAL.items || []).filter(x => !q || (x.name + ' ' + x.date + ' ' + x.model).toLowerCase().includes(q));
    document.getElementById('count').innerHTML = `Показано: ${list.length} из ${GAL.total} (сортировка: новые сверху)` +
      (GAL.items.length < GAL.total ? ` <button class="pill" style="margin-left:8px" onclick="galLimit+=180;loadGallery()">Показать ещё (+180)</button>` : '');
    out.className = 'grid';
    out.innerHTML = list.map(x => `
      <div class="card">
        <div class="thumb-wrap">
          <img class="thumb" loading="lazy" src="${x.url}" alt="" onclick="openGalleryMeta('${x.url}','${esc(x.rel)}')">
          <div class="thumb-badges"><span class="badge accent">${esc(x.date)}</span><span class="badge ${modelBadgeCls(x.model)}">${esc(x.model)}</span></div>
        </div>
        <div class="body">
          <div class="title" style="font-size:13px">${esc(x.name)}</div>
          <div class="actions">
            <button class="copy" onclick="openGalleryMeta('${x.url}','${esc(x.rel)}')">Промпт</button>
            ${galScope!=='favorites' ? `<button class="copy" onclick="favGalleryItem('${esc(x.rel)}', this)">★ В избр.</button>` : ''}
            <button class="copy" style="color:var(--err)" onclick="delGalleryItem('${esc(x.rel)}', this)">Удалить</button>
          </div>
        </div>
      </div>`).join('') || '<div style="color:var(--muted)">В этой категории пока пусто.</div>';
  } else if (tab === 'civitai') {
    document.getElementById('count').textContent = '';
    out.className = '';
    out.innerHTML = `<div class="studio">
      <div class="panel">
        <div class="panel-title"><span>Скачать модель или LoRA с Civitai / Civitai Red</span></div>
        <p style="font-size:12.5px;color:var(--text-2);margin:0 0 12px">Вставь ссылку (<code>civitai.com/models/...</code> или <code>civitai.red/models/...</code>). Подтянутся обложка, триггер-теги и описание.</p>
        <div style="display:flex;gap:8px;margin-bottom:10px">
          <input type="text" id="civ-url" style="flex:1" placeholder="https://civitai.com/models/... или https://civitai.red/models/..." value="${civitaiPreview ? esc('https://civitai.com/models/' + civitaiPreview.modelId) : ''}">
          <button class="primary" onclick="fetchCivitaiMeta()">Проверить</button>
        </div>
        <span id="civ-status" style="font-size:12px;color:var(--muted)"></span>
      </div>
      <div class="panel">
        <div class="panel-title"><span>Предпросмотр и установка в ComfyUI</span></div>
        ${civitaiPreview ? `
          <div style="margin-bottom:12px">
            <label style="font-size:12px;color:var(--text-2);display:block;margin-bottom:4px">Версия модели (${(civitaiPreview.versions||[]).length}):</label>
            <select style="width:100%" onchange="selectCivitaiVersion(this.value)">
              ${(civitaiPreview.versions || [civitaiPreview]).map(v => `<option value="${esc(v.versionId)}" ${String(v.versionId)===String(civitaiPreview.versionId)?'selected':''}>${esc(v.versionName)} — [${esc(v.baseModel)}] (${Math.round((v.sizeKB||0)/1024)} МБ)</option>`).join('')}
            </select>
          </div>
          <div style="display:flex;gap:14px;align-items:flex-start;margin-bottom:12px;flex-wrap:wrap">
            ${civitaiPreview.coverUrl ? `<img src="${esc(civitaiPreview.coverUrl)}" style="width:150px;height:150px;object-fit:cover;border-radius:8px;border:1px solid var(--border)">` : ''}
            <div style="flex:1;min-width:200px">
              <div class="title">${esc(civitaiPreview.name)} <span class="badge accent">${esc(civitaiPreview.type)}</span> <span class="badge">${esc(civitaiPreview.baseModel)}</span></div>
              <div style="font-size:12px;color:var(--muted);margin:4px 0">${esc(civitaiPreview.fileName)} (${Math.round((civitaiPreview.sizeKB||0)/1024)} МБ)</div>
              <div style="font-size:12.5px;color:var(--text-2);margin-top:6px">${esc(civitaiPreview.description || 'Без описания')}</div>
            </div>
          </div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:12px">
            <label style="font-size:12px;color:var(--text-2)">Группа / Категория:
              <select id="civ-cat" style="width:100%;margin-top:4px">
                <option value="Перс" ${(civitaiPreview.suggestedCat||'Перс')==='Перс'?'selected':''}>Персонаж</option>
                <option value="Сцена" ${civitaiPreview.suggestedCat==='Сцена'?'selected':''}>Сцена / Одежда / Поза</option>
                <option value="Стиль" ${civitaiPreview.suggestedCat==='Стиль'?'selected':''}>Стиль</option>
                <option value="Свет" ${civitaiPreview.suggestedCat==='Свет'?'selected':''}>Свет</option>
                <option value="Уск" ${civitaiPreview.suggestedCat==='Уск'?'selected':''}>Ускоритель</option>
              </select>
            </label>
            <label style="font-size:12px;color:var(--text-2)">Название (для файла и карточки):
              <input type="text" id="civ-name" style="width:100%;margin-top:4px" value="${esc(civitaiPreview.cleanName || civitaiPreview.name || '')}">
            </label>
          </div>
          <div style="font-size:12px;color:var(--text-2);margin-bottom:4px">Триггер-теги:</div>
          <div class="tags" style="margin-bottom:12px">${esc((civitaiPreview.trainedWords || []).join(', ') || '(нет триггер-тегов)')}</div>
          <button class="primary" id="civ-dl-btn" onclick="startCivitaiDownload()">Скачать в ComfyUI</button>
          <div class="progress-bar"><div class="progress-fill" id="civ-fill"></div></div>
          <div id="civ-dl-status" style="font-size:12px;color:var(--text-2)"></div>
        ` : `<div style="color:var(--muted);font-size:13px">Вставь ссылку слева и нажми «Проверить».</div>`}
      </div>
    </div>`;
  } else if (tab === 'gen') {
    document.getElementById('count').textContent = '';
    out.className = '';
    out.innerHTML = `<div class="studio">
      <div class="panel">
        <div class="panel-title"><span>1. Параметры и идея</span><select id="llm-model-select" style="padding:4px 8px;font-size:12px" onchange="activeLlmModel=this.value"><option value="${esc(activeLlmModel)}">${esc(activeLlmModel)}</option></select></div>
        <div id="comfy-active-badge" style="font-size:12px;color:var(--text-2);margin:-6px 0 10px">${COMFY_ACTIVE.model ? `В ComfyUI: <span class="badge ${modelBadgeCls(COMFY_ACTIVE.family)}">${esc(COMFY_ACTIVE.family || 'Модель')}</span> <b>${esc(COMFY_ACTIVE.model)}</b>` : 'Модель в ComfyUI определится после первого запуска генерации'}</div>
        <div class="mode-grid">
          <button class="mode-btn ${genMode==='anima_nd'?'active':''}" onclick="setGenMode('anima_nd')"><strong>Anima (Описательный)</strong><span>100–150 слов</span></button>
          <button class="mode-btn ${genMode==='danbooru'?'active':''}" onclick="setGenMode('danbooru')"><strong>Illustrious / Danbooru</strong><span>Теги через запятую</span></button>
          <button class="mode-btn ${genMode==='krea2'?'active':''}" onclick="setGenMode('krea2')"><strong>Krea 2 Turbo</strong><span>Живое фотоописание</span></button>
          ${getCustomModes().map(m => `<button class="mode-btn ${genMode===m.id?'active':''}" onclick="setGenMode('${m.id}')" style="position:relative"><strong>${esc(m.name)}</strong><span>${m.source==='folder'?'Из папки':'Загружен'}</span>${m.source==='browser'?`<span onclick="removeBrowserMode(event,'${m.id}')" style="position:absolute;top:6px;right:8px;color:var(--err);font-weight:700">×</span>`:''}</button>`).join('')}
        </div>
        <div style="display:flex;gap:8px;align-items:center;margin:0 0 12px"><input type="file" id="txt-mode-file" accept=".txt" multiple style="display:none" onchange="loadTxtModes(this)"><button class="pill" onclick="document.getElementById('txt-mode-file').click()">Загрузить .txt как кнопку</button></div>
        <div style="position:relative"><input type="text" id="gen-lora-q" style="width:100%" placeholder="Поиск LoRA..." oninput="filterGenLoras()" onfocus="filterGenLoras()"><div class="lora-search-list" id="gen-lora-list"></div></div>
        <div class="picked-grid" id="gen-picked"></div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px">${MOOD_PRESETS.map(([lbl, txt]) => `<button class="pill" onclick="appendMood('${txt}')">${lbl}</button>`).join('')}</div>
        <textarea id="gen-idea" rows="4" placeholder="Опиши сцену на русском (Ctrl+Enter)..." style="width:100%;resize:vertical" onkeydown="if(event.ctrlKey&&event.key==='Enter')runLlmGen()"></textarea>
        <div style="display:flex;gap:12px;align-items:center;margin-top:12px"><button class="primary" id="gen-btn" onclick="runLlmGen()">Сгенерировать промт</button><span id="gen-status" style="font-size:12px;color:var(--muted)"></span></div>
      </div>
      <div class="panel">
        <div class="panel-title"><span>2. Готовый результат для ComfyUI</span></div>
        <textarea id="gen-out" rows="7" style="width:100%;font-family:ui-monospace,monospace;font-size:12.5px" placeholder="Positive Prompt..."></textarea>
        <div class="actions" style="margin:8px 0 14px"><button class="copy" onclick="copyText(document.getElementById('gen-out').value, this)">Копировать Positive</button></div>
        <textarea id="gen-neg" rows="3" style="width:100%;font-family:ui-monospace,monospace;font-size:12.5px">${NEG_DEFAULTS[genMode] || NEG_DEFAULTS.anima_nd}</textarea>
        <div class="actions" style="margin-top:8px"><button class="copy" onclick="copyText(document.getElementById('gen-neg').value, this)">Копировать Negative</button></div>
      </div>
    </div><div id="gen-history"></div>`;
    renderPickedLoras(); renderHistory();
  } else if (tab === 'settings') {
    document.getElementById('count').textContent = '';
    out.className = '';
    out.innerHTML = `<div class="panel" style="max-width:640px">
      <div class="panel-title"><span>Настройки ComfyUI Studio</span></div>
      <div style="display:flex;flex-direction:column;gap:12px">
        <label style="font-size:12.5px;color:var(--text-2)">Путь к папке ComfyUI:<br><input type="text" id="cfg-comfy" style="width:100%;margin-top:4px" value="${esc(CFG.comfy_dir || '')}" placeholder="/path/to/ComfyUI"></label>
        <label style="font-size:12.5px;color:var(--text-2)">Civitai API Key (опционально, для моделей с авторизацией):<br><input type="password" id="cfg-civkey" style="width:100%;margin-top:4px" value="${esc(CFG.civitai_api_key || '')}" placeholder="Ваш токен Civitai"></label>
        <label style="font-size:12.5px;color:var(--text-2)">Адрес Ollama:<br><input type="text" id="cfg-ollama" style="width:100%;margin-top:4px" value="${esc(CFG.ollama_url || 'http://127.0.0.1:11434')}"></label>
        <div style="display:flex;gap:10px;align-items:center"><button class="primary" onclick="saveSettingsForm()">Сохранить и пересканировать</button><span id="cfg-status" style="font-size:12px;color:var(--ok)"></span></div>
      </div>
    </div>`;
  }
}

function openLb(src) { document.getElementById('lb-meta').style.display = 'none'; document.getElementById('lb-img').src = src; document.getElementById('lb').classList.add('open'); }
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') { document.getElementById('lb').classList.remove('open'); const box = document.getElementById('gen-lora-list'); if (box) box.classList.remove('open'); }
});
loadInitial();
</script>
</body>
</html>"""


class StudioHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/":
            body = HTML_TEMPLATE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif parsed.path == "/api/data":
            self._send_json(200, scan_data(load_config()))
        elif parsed.path == "/api/config":
            self._send_json(200, load_config())
        elif parsed.path == "/api/status":
            def port_up(host, port):
                try:
                    with socket.create_connection((host, port), timeout=0.3):
                        return True
                except Exception:
                    return False
            cfg = load_config()
            op = urllib.parse.urlparse(cfg.get("ollama_url") or "http://127.0.0.1:11434")
            comfy_ok = port_up("127.0.0.1", 8188)
            active_model, active_family, active_loras = "", "", []
            if comfy_ok:
                try:
                    hist = json.loads(urllib.request.urlopen("http://127.0.0.1:8188/history?max_items=1", timeout=0.6).read())
                    if hist:
                        graph = next(iter(hist.values()))["prompt"][2]
                        for node in graph.values():
                            ct = node.get("class_type", "")
                            inp = node.get("inputs") or {}
                            if ("CheckpointLoader" in ct or "UNet" in ct or "Unet" in ct) and not active_model:
                                for mk in ("ckpt_name", "unet_name", "model_name"):
                                    if isinstance(inp.get(mk), str) and inp[mk].strip():
                                        raw_m = os.path.basename(inp[mk].strip())
                                        active_family, _, active_model = infer_model_cat(raw_m, raw_m)
                                        if active_family == "Другая":
                                            active_family = normalize_base_model(raw_m) or ""
                                        break
                            if "Power Lora Loader" in ct:
                                for lv in inp.values():
                                    if isinstance(lv, dict) and lv.get("on") and lv.get("lora"):
                                        active_loras.append(os.path.basename(lv["lora"]))
                            elif "LoraLoader" in ct and isinstance(inp.get("lora_name"), str):
                                active_loras.append(os.path.basename(inp["lora_name"]))
                except Exception:
                    pass
            self._send_json(200, {
                "comfy": comfy_ok,
                "llm": port_up(op.hostname or "127.0.0.1", op.port or 11434),
                "active_model": active_model,
                "active_family": active_family,
                "active_loras": active_loras,
            })
        elif parsed.path == "/api/civitai/status":
            with DOWNLOAD_LOCK:
                self._send_json(200, dict(DOWNLOAD_STATE))
        elif parsed.path == "/api/gallery":
            qs = urllib.parse.parse_qs(parsed.query)
            self._send_json(200, scan_gallery(
                load_config(),
                scope=qs.get("scope", ["recent"])[0],
                date_f=qs.get("date", ["Все"])[0],
                model_f=qs.get("model", ["Все"])[0],
                limit=int(qs.get("limit", ["180"])[0] or 180),
            ))
        elif parsed.path == "/api/gallery/meta":
            qs = urllib.parse.parse_qs(parsed.query)
            fp = resolve_output_path(load_config(), qs.get("rel", [""])[0])
            self._send_json(200, extract_png_meta(fp) if fp else {"positive": "", "negative": "", "seed": ""})
        elif parsed.path == "/output_img":
            qs = urllib.parse.parse_qs(parsed.query)
            fp = resolve_output_path(load_config(), qs.get("rel", [""])[0])
            if fp:
                ext = os.path.splitext(fp)[1].lower()
                ctype = {".png": "image/png", ".webp": "image/webp"}.get(ext, "image/jpeg")
                data = open(fp, "rb").read()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_response(404)
                self.end_headers()
        elif parsed.path == "/local_img":
            qs = urllib.parse.parse_qs(parsed.query)
            img_path = qs.get("path", [""])[0]
            cfg = load_config()
            comfy_models = os.path.realpath(os.path.join(cfg.get("comfy_dir", ""), "models"))
            real_img = os.path.realpath(img_path)
            if comfy_models and real_img.startswith(comfy_models) and os.path.isfile(real_img):
                ext = os.path.splitext(real_img)[1].lower()
                ctype = {".png": "image/png", ".webp": "image/webp"}.get(ext, "image/jpeg")
                data = open(real_img, "rb").read()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_response(404)
                self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        try:
            body = self._read_json()
            if parsed.path == "/api/config":
                cfg = load_config()
                for k in ("comfy_dir", "civitai_api_key", "ollama_url"):
                    if k in body:
                        cfg[k] = str(body[k]).strip()
                save_config(cfg)
                self._send_json(200, cfg)
            elif parsed.path == "/api/civitai/fetch":
                cfg = load_config()
                info = fetch_civitai_info(body.get("url", ""), cfg.get("civitai_api_key", ""))
                self._send_json(200, info)
            elif parsed.path == "/api/civitai/download":
                with DOWNLOAD_LOCK:
                    if DOWNLOAD_STATE["active"]:
                        self._send_json(409, {"error": "Уже идёт скачивание"})
                        return
                    DOWNLOAD_STATE.update({"active": True, "progress": 0, "status": "Старт скачивания...", "error": "", "done": False})
                cfg = load_config()
                threading.Thread(target=download_civitai_worker, args=(body, cfg), daemon=True).start()
                self._send_json(200, {"ok": True})
            elif parsed.path == "/api/gallery/favorite":
                cfg = load_config()
                fp = resolve_output_path(cfg, body.get("rel", ""))
                if not fp:
                    self._send_json(404, {"error": "Файл не найден"})
                    return
                m_d = re.search(r"(20\d{2}-\d{2}-\d{2})", body.get("rel", ""))
                d_str = m_d.group(1) if m_d else datetime.fromtimestamp(os.path.getmtime(fp)).strftime("%Y-%m-%d")
                dst_dir = os.path.join(cfg["comfy_dir"], "output", "Избранное", d_str)
                os.makedirs(dst_dir, exist_ok=True)
                dst = os.path.join(dst_dir, os.path.basename(fp))
                if os.path.exists(dst):
                    s, e = os.path.splitext(os.path.basename(fp))
                    dst = os.path.join(dst_dir, f"{s}_{int(datetime.now().timestamp())}{e}")
                shutil.move(fp, dst)
                self._send_json(200, {"ok": True})
            elif parsed.path == "/api/gallery/delete":
                fp = resolve_output_path(load_config(), body.get("rel", ""))
                if not fp:
                    self._send_json(404, {"error": "Файл не найден"})
                    return
                os.remove(fp)
                self._send_json(200, {"ok": True})
            elif parsed.path == "/api/inspect_image":
                raw = base64.b64decode(body.get("b64", "") or "")
                self._send_json(200, extract_png_meta_bytes(raw))
            else:
                self.send_response(404)
                self.end_headers()
        except Exception as e:
            self._send_json(400, {"error": str(e)})


def main():
    cfg = load_config()
    port = int(cfg.get("port") or 8765)
    srv = ThreadingHTTPServer(("127.0.0.1", port), StudioHandler)
    print(f"ComfyUI Studio running on http://127.0.0.1:{port} (ComfyUI: {cfg.get('comfy_dir') or 'not set'})")
    srv.serve_forever()


if __name__ == "__main__":
    main()
