"""把公开真实道路数据集整理成可训练的 YOLO 格式（混合架构快路径用）。

数据来源：Zenodo 18871460「Urban Community Issues Object Detection Dataset」
（CC-BY-4.0）。实测 zip 结构为**按类别分文件夹**：
    Data_sets/<类别>/images/*.jpg
    Data_sets/<类别>/labels/*.txt   （YOLO 归一化 cx cy w h）
7 个类别文件夹：animal / traffic_lights / waste_container / pothole /
cracks / open_manhole / good_road。无 classes.txt/data.yaml，类别由文件夹名
决定；good_road 的标签是**空文件**（负样本：正常路面，无目标框）。

本脚本只保留与知识库 C02/C03 对应、能本地训练的高频道路问题，其余长尾
（animal/traffic_lights/waste_container）不属于市政上报范围，交给 VLM 兜底。

目标 4 类（输出顺序即 YOLO 类别 id，与 app/detector.py 的 CLASS_MAP 对齐）：
    pothole      → C03 路面破损坑洼   （原始文件夹 pothole，300 张）
    crack        → C03 路面破损坑洼   （原始文件夹 cracks，166 张）
    open_manhole → C02 井盖缺失       （原始文件夹 open_manhole，152 张）
    good_road    → 负样本             （原始文件夹 good_road，100 张，空标签）

用法:
    python scripts/prepare_road_data.py
    python scripts/prepare_road_data.py --val 0.15 --test 0.15 --seed 42

产出:
    data/real_road/{images,labels}/{train,val,test}/
    data/real_road/road.yaml
    data/real_road/prepare_report.md / .json
"""
from __future__ import annotations

import argparse
import json
import random
import re
import shutil
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "real_road"

# 目标类别：输出 id 顺序 + 原始文件夹同义词。good_road 是负样本（保留空标签）。
TARGETS = [
    ("pothole", ["pothole", "potholes"]),
    ("crack", ["crack", "cracks"]),
    ("open_manhole", ["open_manhole", "open manhole", "manhole"]),
    ("good_road", ["good_road", "good road", "normal_road"]),
]
TARGET_NAMES = [t[0] for t in TARGETS]
NEGATIVE = "good_road"  # 负样本类别名：空标签也要保留
IMG_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def norm(s: str) -> str:
    return re.sub(r"[\s_\-]+", " ", s.strip().lower())


def build_folder_map() -> dict[str, int]:
    """原始文件夹名（归一化）→ 目标 id。"""
    m: dict[str, int] = {}
    for idx, (_, syns) in enumerate(TARGETS):
        for s in syns:
            m[norm(s)] = idx
    return m


def find_class_folders(raw: Path) -> list[Path]:
    """找含 images/ 子目录的类别文件夹（兼容 Data_sets/ 外层包裹）。"""
    folders = []
    for img_dir in raw.rglob("images"):
        if img_dir.is_dir() and (img_dir.parent / "labels").is_dir():
            folders.append(img_dir.parent)
    return sorted(folders)


def parse_boxes(label: Path, target_id: int) -> list[str]:
    """读原始标签，把框重写成目标 id；校验坐标在 0~1。空标签返回 []。"""
    if not label.exists():
        return []
    out: list[str] = []
    for ln in label.read_text(encoding="utf-8", errors="replace").splitlines():
        p = ln.split()
        if len(p) < 5:
            continue
        try:
            vals = [float(x) for x in p[1:5]]
        except ValueError:
            continue
        if not all(0.0 <= v <= 1.0 for v in vals):
            continue
        out.append(f"{target_id} " + " ".join(f"{v:.6f}" for v in vals))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", default=str(OUT / "Data_sets.zip"))
    ap.add_argument("--val", type=float, default=0.15)
    ap.add_argument("--test", type=float, default=0.15)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    zip_path = Path(args.zip)
    if not zip_path.exists():
        print(f"[错误] 找不到数据集压缩包：{zip_path}")
        print("       请先下载 Zenodo 18871460 的 Data_sets.zip 到该路径。")
        return 1

    raw = OUT / "raw"
    if not raw.exists() or not any(raw.iterdir()):
        print(f"解压 {zip_path.name} → {raw} ...")
        raw.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(raw)
    else:
        print(f"已存在解压目录，跳过解压：{raw}")

    fmap = build_folder_map()
    folders = find_class_folders(raw)
    print(f"发现类别文件夹：{[f.name for f in folders]}")

    samples: list[dict] = []
    per_folder: dict[str, dict] = {}
    skipped_folders: list[str] = []
    empty_non_neg = 0

    for folder in folders:
        tid = fmap.get(norm(folder.name))
        img_dir = folder / "images"
        lbl_dir = folder / "labels"
        imgs = [p for p in img_dir.iterdir() if p.suffix.lower() in IMG_EXTS]
        if tid is None:
            skipped_folders.append(folder.name)
            per_folder[folder.name] = {"images": len(imgs), "kept": 0, "target": None}
            continue
        kept = 0
        boxes = 0
        for img in imgs:
            label = lbl_dir / (img.stem + ".txt")
            lines = parse_boxes(label, tid)
            # 非负样本类别若标签为空，说明缺标注，不可用
            if not lines and TARGET_NAMES[tid] != NEGATIVE:
                empty_non_neg += 1
                continue
            samples.append({
                "img": img, "lines": lines, "primary": tid,
                "n_boxes": len(lines), "src": folder.name,
            })
            kept += 1
            boxes += len(lines)
        per_folder[folder.name] = {
            "images": len(imgs), "kept": kept, "boxes": boxes,
            "target": TARGET_NAMES[tid],
        }

    print(f"目标样本 {len(samples)}（跳过非目标文件夹 {skipped_folders}，"
          f"非负样本空标签丢弃 {empty_non_neg}）")
    if not samples:
        print("[错误] 没有可用样本，终止。")
        return 1

    # 分层划分：按目标类别分组各自切分，保证各类比例一致
    rng = random.Random(args.seed)
    by_cls: dict[int, list[dict]] = defaultdict(list)
    for s in samples:
        by_cls[s["primary"]].append(s)
    split: dict[str, list[dict]] = {"train": [], "val": [], "test": []}
    for cls, group in by_cls.items():
        rng.shuffle(group)
        n = len(group)
        n_test = max(1, round(n * args.test)) if n >= 3 else 0
        n_val = max(1, round(n * args.val)) if n >= 3 else 0
        split["test"].extend(group[:n_test])
        split["val"].extend(group[n_test:n_test + n_val])
        split["train"].extend(group[n_test + n_val:])

    for sp in split:
        (OUT / "images" / sp).mkdir(parents=True, exist_ok=True)
        (OUT / "labels" / sp).mkdir(parents=True, exist_ok=True)
    img_counts: dict[str, Counter] = {sp: Counter() for sp in split}
    box_counts: dict[str, Counter] = {sp: Counter() for sp in split}
    for sp, group in split.items():
        for s in group:
            out_name = f"{TARGET_NAMES[s['primary']]}_{s['img'].stem}"
            shutil.copy2(s["img"], OUT / "images" / sp / (out_name + s["img"].suffix.lower()))
            (OUT / "labels" / sp / (out_name + ".txt")).write_text(
                ("\n".join(s["lines"]) + "\n") if s["lines"] else "", encoding="utf-8")
            img_counts[sp][TARGET_NAMES[s["primary"]]] += 1
            box_counts[sp][TARGET_NAMES[s["primary"]]] += s["n_boxes"]

    yaml_path = OUT / "road.yaml"
    yaml_path.write_text(
        f"path: {OUT.as_posix()}\n"
        "train: images/train\nval: images/val\ntest: images/test\n"
        f"nc: {len(TARGET_NAMES)}\n"
        f"names: {TARGET_NAMES}\n",
        encoding="utf-8",
    )

    report = {
        "source": "Zenodo 18871460 Urban Community Issues (CC-BY-4.0)",
        "layout": "per-class folders: Data_sets/<class>/{images,labels}",
        "per_folder": per_folder,
        "skipped_folders": skipped_folders,
        "empty_non_negative_dropped": empty_non_neg,
        "valid_samples": len(samples),
        "split_sizes": {sp: len(g) for sp, g in split.items()},
        "image_counts_per_split": {sp: dict(c) for sp, c in img_counts.items()},
        "box_counts_per_split": {sp: dict(c) for sp, c in box_counts.items()},
        "targets": TARGET_NAMES,
        "negative_class": NEGATIVE,
        "seed": args.seed,
    }
    (OUT / "prepare_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    md = ["# 道路数据集整理报告", "",
          f"- 来源：{report['source']}",
          f"- 布局：{report['layout']}",
          f"- 有效样本：{len(samples)}（good_road 为空标签负样本）",
          f"- 跳过的非目标文件夹：{', '.join(skipped_folders)}", "",
          "## 各文件夹处理", "",
          "| 原始文件夹 | 图片 | 保留 | 映射目标 |", "|---|---|---|---|"]
    for fname, info in per_folder.items():
        md.append(f"| {fname} | {info['images']} | {info['kept']} | {info['target'] or '—（交VLM）'} |")
    md += ["", "## 划分（按目标类别分层）", "",
           "| 集合 | 样本数 |", "|---|---|"]
    for sp in ("train", "val", "test"):
        md.append(f"| {sp} | {len(split[sp])} |")
    md += ["", "## 各集合每类图片数", "",
           "| 类别 | train | val | test |", "|---|---|---|---|"]
    for name in TARGET_NAMES:
        md.append(f"| {name} | {img_counts['train'][name]} | {img_counts['val'][name]} | {img_counts['test'][name]} |")
    md += ["", f"数据配置：`{yaml_path.relative_to(ROOT).as_posix()}`",
           "下一步：`python scripts/train_road.py --data data/real_road/road.yaml`"]
    (OUT / "prepare_report.md").write_text("\n".join(md), encoding="utf-8")

    print("\n===== 整理完成 =====")
    print(f"划分：train {len(split['train'])} / val {len(split['val'])} / test {len(split['test'])}")
    for name in TARGET_NAMES:
        print(f"  {name:14} train {img_counts['train'][name]:3} / val {img_counts['val'][name]:2} / test {img_counts['test'][name]:2}")
    print(f"数据配置：{yaml_path}")
    print(f"报告：{OUT / 'prepare_report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())