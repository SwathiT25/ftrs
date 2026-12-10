import json

sample_file = "output/sample_record.json"
with open(sample_file) as f:
    rec = json.load(f)

print("Sample record keys count:", len(rec.keys()))
print("All keys in sample record:")
for k in sorted(rec.keys()):
    val = rec[k]
    val_type = type(val).__name__
    print(f"  {k}: {val_type}")
