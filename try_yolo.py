from ultralytics import YOLO

model = YOLO(r"D:\qoder项目\neu-det-yolo\runs\detect\runs\baseline\weights\best.pt")
results = model.predict(r"data\test_samples\sample_04_zhandao.jpg", save=True)
print("检出的框:", results[0].boxes)