"""Minimal S2 geometry: lat/lon -> S2 cell, and S2 cell -> its four corners.

Pure stdlib, no new dependencies (same rule the rest of this repo follows). This is the
subset of the S2 library the map needs and nothing else:

    cell_of(lat, lon, level)  -> S2Cell (face, i, j, level, token)
    S2Cell.corners()          -> [(lat, lon)] x 4, CCW, ready for a Leaflet polygon

The S2 model in one paragraph: the sphere is wrapped in a cube, so every point lands on one
of 6 faces at some (u, v) in [-1, 1]^2. (u, v) is warped to (s, t) in [0, 1]^2 by the
"quadratic" transform, which trades exactness for cells of much more uniform area. (s, t) is
scaled to 30-bit integers (i, j), and the Hilbert curve maps that 2-D index to the 1-D cell
id. A cell at level L is just the (i, j) square whose low 30-L bits are dropped; its id is
the leaf id with those bits replaced by a trailing "1" marker bit.

Cell sizes, roughly: level 4 ~ 300 km, level 8 ~ 20 km, level 12 ~ 1.2 km on a side.
"""

import math

MAX_LEVEL = 30
_LOOKUP_BITS = 4
_SWAP_MASK = 0x01
_INVERT_MASK = 0x02

# Hilbert curve: for each of the 4 orientations, where each of the 4 sub-cells sits, and what
# orientation it inherits. Verbatim from the S2 reference tables.
_POS_TO_IJ = ((0, 1, 3, 2), (0, 2, 3, 1), (3, 2, 0, 1), (3, 1, 0, 2))
_POS_TO_ORIENTATION = (_SWAP_MASK, 0, 0, _INVERT_MASK | _SWAP_MASK)

_LOOKUP_POS = [0] * (1 << (2 * _LOOKUP_BITS + 2))
_LOOKUP_IJ = [0] * (1 << (2 * _LOOKUP_BITS + 2))


def _init_lookup(level, i, j, orig_orientation, pos, orientation):
    """Flatten 4 Hilbert levels into a 256-entry table so the id loop runs 8 bits at a time."""
    if level == _LOOKUP_BITS:
        ij = (i << _LOOKUP_BITS) + j
        _LOOKUP_POS[(ij << 2) + orig_orientation] = (pos << 2) + orientation
        _LOOKUP_IJ[(pos << 2) + orig_orientation] = (ij << 2) + orientation
        return
    level += 1
    i, j, pos = i << 1, j << 1, pos << 2
    for sub in range(4):
        ij = _POS_TO_IJ[orientation][sub]
        _init_lookup(
            level,
            i + (ij >> 1),
            j + (ij & 1),
            orig_orientation,
            pos + sub,
            orientation ^ _POS_TO_ORIENTATION[sub],
        )


for _o in (0, _SWAP_MASK, _INVERT_MASK, _SWAP_MASK | _INVERT_MASK):
    _init_lookup(0, 0, 0, _o, 0, _o)


# --- projections -------------------------------------------------------------------------

def _xyz_from_latlon(lat, lon):
    phi, theta = math.radians(lat), math.radians(lon)
    c = math.cos(phi)
    return c * math.cos(theta), c * math.sin(theta), math.sin(phi)


def _latlon_from_xyz(x, y, z):
    return (math.degrees(math.atan2(z, math.hypot(x, y))), math.degrees(math.atan2(y, x)))


def _face_uv_from_xyz(x, y, z):
    """Pick the cube face the point projects onto, and its (u, v) on that face."""
    ax, ay, az = abs(x), abs(y), abs(z)
    if ax >= ay and ax >= az:
        return (0, y / x, z / x) if x > 0 else (3, z / x, y / x)
    if ay >= az:
        return (1, -x / y, z / y) if y > 0 else (4, z / y, -x / y)
    return (2, -x / z, -y / z) if z > 0 else (5, -y / z, -x / z)


def _xyz_from_face_uv(face, u, v):
    if face == 0:
        return 1.0, u, v
    if face == 1:
        return -u, 1.0, v
    if face == 2:
        return -u, -v, 1.0
    if face == 3:
        return -1.0, -v, -u
    if face == 4:
        return v, -1.0, -u
    return v, u, -1.0


def _st_from_uv(u):
    """Quadratic transform -- the one Google settled on; keeps cell areas within ~2.08x."""
    return 0.5 * math.sqrt(1 + 3 * u) if u >= 0 else 1 - 0.5 * math.sqrt(1 - 3 * u)


def _uv_from_st(s):
    return (1 / 3) * (4 * s * s - 1) if s >= 0.5 else (1 / 3) * (1 - 4 * (1 - s) * (1 - s))


def _ij_from_st(s):
    return max(0, min((1 << MAX_LEVEL) - 1, int(math.floor(s * (1 << MAX_LEVEL)))))


def _id_from_face_ij(face, i, j):
    """Interleave (i, j) along the Hilbert curve into a leaf cell id."""
    bits = face & _SWAP_MASK
    n = face << (2 * MAX_LEVEL + 1 - 3)  # face occupies the 3 bits above the 60 position bits
    n <<= 2
    for k in range(7, -1, -1):
        mask = (1 << _LOOKUP_BITS) - 1
        bits += ((i >> (k * _LOOKUP_BITS)) & mask) << (_LOOKUP_BITS + 2)
        bits += ((j >> (k * _LOOKUP_BITS)) & mask) << 2
        bits = _LOOKUP_POS[bits]
        n |= (bits >> 2) << (k * 2 * _LOOKUP_BITS)
        bits &= _SWAP_MASK | _INVERT_MASK
    return n * 2 + 1  # the trailing 1 bit marks the level (leaf)


def _parent_id(cell_id, level):
    lsb = 1 << (2 * (MAX_LEVEL - level))
    return (cell_id & ~(lsb - 1)) | lsb


def _token(cell_id):
    """Standard S2 token: lowercase hex, trailing zeros stripped ('X' for cell 0)."""
    if cell_id == 0:
        return "X"
    return f"{cell_id:016x}".rstrip("0")


# --- public API --------------------------------------------------------------------------

class S2Cell:
    """One S2 cell, kept as (face, i, j, level) because that is what corners() needs."""

    __slots__ = ("face", "i", "j", "level", "token")

    def __init__(self, face, i, j, level, token):
        self.face, self.i, self.j, self.level, self.token = face, i, j, level, token

    def corners(self):
        """Four (lat, lon) corners in CCW order. Edges are geodesics; at the levels this UI
        draws, the straight-line rendering between corners is visually indistinguishable."""
        size = 1 << (MAX_LEVEL - self.level)
        scale = 1.0 / (1 << MAX_LEVEL)
        out = []
        for di, dj in ((0, 0), (size, 0), (size, size), (0, size)):
            u = _uv_from_st((self.i + di) * scale)
            v = _uv_from_st((self.j + dj) * scale)
            out.append(_latlon_from_xyz(*_xyz_from_face_uv(self.face, u, v)))
        return out

    def center(self):
        size = 1 << (MAX_LEVEL - self.level)
        scale = 1.0 / (1 << MAX_LEVEL)
        u = _uv_from_st((self.i + size / 2) * scale)
        v = _uv_from_st((self.j + size / 2) * scale)
        return _latlon_from_xyz(*_xyz_from_face_uv(self.face, u, v))


def cell_of(lat, lon, level):
    """The S2 cell at `level` containing (lat, lon)."""
    level = max(0, min(MAX_LEVEL, int(level)))
    face, u, v = _face_uv_from_xyz(*_xyz_from_latlon(lat, lon))
    i, j = _ij_from_st(_st_from_uv(u)), _ij_from_st(_st_from_uv(v))
    token = _token(_parent_id(_id_from_face_ij(face, i, j), level))
    size = 1 << (MAX_LEVEL - level)
    return S2Cell(face, (i // size) * size, (j // size) * size, level, token)


def _face_ij_from_id(cell_id):
    """Inverse of _id_from_face_ij: (face, i, j) of a cell id. For a non-leaf cell the (i, j) are those of a leaf
    near its middle, so the caller floors them to the cell size (as cell_of does)."""
    face = cell_id >> (2 * MAX_LEVEL + 1)
    bits = face & _SWAP_MASK
    i = j = 0
    mask = (1 << _LOOKUP_BITS) - 1
    for k in range(7, -1, -1):
        nbits = (MAX_LEVEL - 7 * _LOOKUP_BITS) if k == 7 else _LOOKUP_BITS
        bits += ((cell_id >> (k * 2 * _LOOKUP_BITS + 1)) & ((1 << (2 * nbits)) - 1)) << 2
        bits = _LOOKUP_IJ[bits]
        i += (bits >> (_LOOKUP_BITS + 2)) << (k * _LOOKUP_BITS)
        j += ((bits >> 2) & mask) << (k * _LOOKUP_BITS)
        bits &= _SWAP_MASK | _INVERT_MASK
    return face, i, j


def cell_from_token(token):
    """The S2Cell a token names (the inverse of cell_of(...).token); ValueError for anything that is not a cell token."""
    t = str(token or "").strip().lower()
    if not t or len(t) > 16 or any(ch not in "0123456789abcdef" for ch in t):
        raise ValueError(f"not an S2 cell token: {token!r}")
    cell_id = int(t.ljust(16, "0"), 16)
    lsb = cell_id & -cell_id
    if cell_id == 0 or (lsb.bit_length() - 1) % 2:
        raise ValueError(f"not an S2 cell token: {token!r}")
    level = MAX_LEVEL - (lsb.bit_length() - 1) // 2
    face = cell_id >> (2 * MAX_LEVEL + 1)
    if face > 5:
        raise ValueError(f"not an S2 cell token: {token!r}")
    face, i, j = _face_ij_from_id(cell_id)
    size = 1 << (MAX_LEVEL - level)
    return S2Cell(face, (i // size) * size, (j // size) * size, level, _token(cell_id))


def cell_edge_km(level):
    """Rough edge length of a level-L cell at the equator, for the legend."""
    return 40075.017 / 4 / (1 << level)


if __name__ == "__main__":  # self-check: python s2.py
    # A cell must contain the point it was built from, and neighbouring points at a coarse
    # level must collapse to the same token while distant ones must not.
    for lat, lon in ((13.0827, 80.2707), (-33.86, 151.21), (64.15, -21.94), (0, 0), (89.9, 179.9)):
        for lv in (0, 4, 8, 12, 16):
            c = cell_of(lat, lon, lv)
            cs = c.corners()
            lats = [p[0] for p in cs]
            assert c.token == cell_of(*c.center(), lv).token, (lat, lon, lv)
            if lv >= 4 and abs(lat) < 85:
                assert min(lats) - 1e-6 <= lat <= max(lats) + 1e-6, (lat, lon, lv, cs)
    assert cell_of(13.0827, 80.2707, 6).token == cell_of(13.09, 80.28, 6).token
    assert cell_of(13.0827, 80.2707, 12).token != cell_of(14.0, 80.28, 12).token
    assert len({cell_of(0, 0, 0).token, cell_of(0, 90, 0).token, cell_of(89, 0, 0).token}) == 3
    print("s2.py self-check OK;  level 4 edge ~%.0f km, level 10 ~%.1f km"
          % (cell_edge_km(4), cell_edge_km(10)))
