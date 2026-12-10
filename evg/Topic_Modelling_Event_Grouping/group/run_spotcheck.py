import sys, pandas as pd, numpy as np
sys.path.insert(0, '/home/sherya/Sharan/Topic_Modelling_Event_Grouping')
import config
from group.dev_run import load
from group.blocking import candidate_pairs
from group.spotcheck import label_pairs
P, E, Etxt = load()
C = candidate_pairs(P, E)
df = label_pairs(P, C, config.STORE / "group_g2_spotcheck.parquet", conc=2)
print(df.same_event.value_counts(dropna=False).to_dict(), "errors", int(df.error.notna().sum()))
