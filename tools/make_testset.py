"""生成测试集标注模板。

`data/dataset/` 下的两份数据集由 tools/make_dataset.py 直接生成带标注的
testset.json，**不需要**跑本脚本。本脚本的用途只有一个：你要换成实拍照片时，
拿它把目录扫成待填的标注模板。

用法：
    python -m tools.make_testset --dir 我的图片目录
    python -m tools.make_testset                       # 默认扫 data/dataset/test
    python -m tools.make_testset --keep                # 保留已填写的标注

产出 data/testset.json，人工填写 gt_issue_id 等字段后即可用于 eval.py。

**标注规范**：
- gt_issue_id 必须取自 data/issues.json，不确定性大的样本填 null 并跳过；
- 一张图存在多个问题时，gt_issue_id 填"最主要、最清晰"的那一个（评测的是 Top-1）；
- 无问题的图片要保留（gt_is_issue=false），用于测误报率。
- 填完记得把 `synthetic` 去掉或改成 false——留 true 的话 eval.py 会一直提示
  "这是合成集"，而那正是你换成实拍之后不该再出现的提示。
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DIR = ROOT / "data" / "dataset" / "test"
OUT_PATH = ROOT / "data" / "testset.json"
EXT = {".jpg", ".jpeg", ".png", ".webp"}


def main() -> int:
    parser = argparse.ArgumentParser(description="生成测试集标注模板")
    parser.add_argument("--dir", default=str(DEFAULT_DIR), help="图片目录")
    parser.add_argument("--out", default=str(OUT_PATH))
    parser.add_argument("--keep", action="store_true", help="保留已填写的标注")
    args = parser.parse_args()

    img_dir = Path(args.dir)
    if not img_dir.exists():
        print(f"[错误] 目录不存在：{img_dir}")
        return 1

    images = sorted(p for p in img_dir.rglob("*") if p.suffix.lower() in EXT)
    if not images:
        print(f"[错误] {img_dir} 下没有找到图片（支持 {', '.join(sorted(EXT))}）")
        return 1

    out_path = Path(args.out)

    # 保留已填标注：按图片相对路径索引旧记录
    existing: dict[str, dict] = {}
    if args.keep and out_path.exists():
        try:
            old = json.loads(out_path.read_text(encoding="utf-8"))
            existing = {item["image"]: item for item in old.get("items", [])}
            print(f"已载入 {len(existing)} 条旧标注")
        except (json.JSONDecodeError, OSError, KeyError):
            print("[警告] 旧标注文件无法解析，将重新生成")

    items = []
    for img in images:
        rel = img.relative_to(ROOT).as_posix() if img.is_relative_to(ROOT) else str(img)
        if rel in existing:
            items.append(existing[rel])
        else:
            items.append(
                {
                    "image": rel,
                    "gt_is_issue": None,  # true / false
                    "gt_issue_id": "",  # 见 issues.json，如 "C01"
                    "gt_issue_name": "",
                    "gt_facility_id": None,  # 有设施编号就填，没有填 null
                    "note": "",
                }
            )

    payload = {
        "version": "1.0",
        # 从扫描目录重新标注，说明用的不是 make_dataset 那套合成图了。
        # eval.py 靠这个字段决定要不要打"合成集"告警。
        "synthetic": False,
        "created": datetime.now().isoformat(timespec="seconds"),
        "total": len(items),
        "items": items,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"\n已生成标注模板：{out_path}")
    print(f"共 {len(items)} 张图片待标注")
    print("\n请为每张图片填写：")
    print("  gt_is_issue       是否存在问题（true / false）")
    print("  gt_issue_id       问题类型编号，取自 data/issues.json")
    print("  gt_issue_name     问题类型名称")
    print("  gt_facility_id    设施编号，看不清填 null")
    print("\n填完后运行：python -m tools.eval")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
