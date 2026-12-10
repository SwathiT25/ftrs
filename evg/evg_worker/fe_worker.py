"""Run stages.entities_stage on a parquet of items in its own process (own copy of the M2 model), so it overlaps the frames stage.
usage: python fe_worker.py <items.parquet> <out_dir>      writes <out_dir>/entities.parquet"""
import sys
from pathlib import Path

import pandas as pd

import stages

if __name__ == "__main__":
    stages.entities_stage(pd.read_parquet(sys.argv[1]), Path(sys.argv[2]))
