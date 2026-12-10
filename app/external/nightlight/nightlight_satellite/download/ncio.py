"""Small NetCDF4/HDF5 helpers shared by all stages."""
import numpy as np


def find_var(ds, path):
    """Walk 'group/subgroup/variable' and return the netCDF variable."""
    parts = path.split("/")
    node = ds
    for p in parts[:-1]:
        node = node.groups[p]
    return node.variables[parts[-1]]


def read(ds, *paths):
    """Return (float32 array with fill->NaN, variable) for the first path that exists."""
    for p in paths:
        try:
            v = find_var(ds, p)
        except (KeyError, AttributeError):
            continue
        a = np.ma.asarray(v[...]).astype(np.float32)
        return np.ma.filled(a, np.nan), v
    return None, None


def find_any(ds, name):
    """Recursive search for a variable called `name` in any group."""
    if name in ds.variables:
        return ds.variables[name]
    for g in ds.groups.values():
        v = find_any(g, name)
        if v is not None:
            return v
    return None


def attr(v, name, default=None):
    try:
        return v.getncattr(name)
    except Exception:
        return default
