"""训练道路问题 YOLOv8 检测器（混合架构快路径前端，CPU 可跑）。

用法:
    python scripts/train_road.py --data data/real_road/road.yaml --epochs 80 --name road
    python scripts/train_road.py --data data/real_road/road.yaml --epochs 80 --name road --model runs/road/weights/best.pt

训练结束后自动在 test 集评估，并把 best.pt 部署到 models/road_best.pt
（app/config.py 的 YOLO_WEIGHTS 默认指向这里，部署后服务端快路径即生效）。

与 NEU-DET 的 scripts/train.py 同一套方法：val 选模型、test 报最终指标，
避免「用训练时见过的数据报成绩」这种虚高。
"""
import argparse
import shutil
from pathlib import Path

from ultralytics import YOLO

ROOT = Path(__file__).resolve().parents[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data/real_road/road.yaml")
    ap.add_argument("--model", default="yolov8n.pt", help="预训练权重或已有 best.pt（微调用）")
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--epochs", type=int, default=80)
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--lr0", type=float, default=0.01)
    ap.add_argument("--name", default="road")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--workers", type=int, default=2, help="Windows CPU 建议 0~2")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--no-deploy", action="store_true", help="训练后不复制到 models/road_best.pt")
    args = ap.parse_args()

    runs_dir = ROOT / "runs"
    if args.resume:
        model = YOLO(runs_dir / args.name / "weights" / "last.pt")
        model.train(resume=True)
    else:
        model = YOLO(args.model)
        model.train(
            data=args.data,
            imgsz=args.imgsz,
            epochs=args.epochs,
            batch=args.batch,
            lr0=args.lr0,
            device=args.device,
            workers=args.workers,
            patience=25,
            cache=True,
            close_mosaic=10,
            project=str(runs_dir),
            name=args.name,
            exist_ok=True,
        )

    best_path = runs_dir / args.name / "weights" / "best.pt"
    best = YOLO(best_path)
    metrics = best.val(data=args.data, split="test", imgsz=args.imgsz, device=args.device)
    print("\n===== 测试集最终指标 =====")
    print(f"mAP@0.5: {metrics.box.map50:.4f}  mAP@0.5:0.95: {metrics.box.map:.4f}")
    # ap50 只含有实例的类别（good_road 是负样本，0 实例被排除），
    # 用 ap_class_index 把每个分数映射回真实类名，避免按 names 全量遍历越界
    for i, cls_idx in enumerate(metrics.box.ap_class_index):
        name = best.names[int(cls_idx)]
        print(f"{name:>16}: AP50 = {metrics.box.ap50[i]:.4f}")

    if not args.no_deploy:
        dest = ROOT / "models" / "road_best.pt"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(best_path, dest)
        print(f"\n已部署快路径权重：{dest}")
        print("服务端启动后，高置信度道路问题将走 YOLO 快路径，跳过 VLM。")


if __name__ == "__main__":
    main()