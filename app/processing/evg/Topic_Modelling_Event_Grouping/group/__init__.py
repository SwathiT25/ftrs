"""Resource budget (coordinator): <= 4 CPU threads, <= 3 GB RAM, GPU only when store/resmon_status.json says flags.gpu_full is false."""
import os, json, pathlib
for _k in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[_k] = "4"
_STATUS = pathlib.Path(__file__).resolve().parents[1] / "store/resmon_status.json"


def flags():
    try:
        return json.loads(_STATUS.read_text()).get("flags", {})
    except Exception:  # noqa: BLE001
        return {}


def cap_threads():
    try:
        import torch
        torch.set_num_threads(4)
    except Exception:  # noqa: BLE001
        pass
    try:
        import faiss
        faiss.omp_set_num_threads(4)
    except Exception:  # noqa: BLE001
        pass
