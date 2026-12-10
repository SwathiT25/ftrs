"""Create a read-only CIFS docker volume for the NAS from a creds file. Prints no secrets.
usage: make_nas_volume.py <nas.env> <volume name> [share] [subdir]
  default share/subdir from the file (NAS_SHARE / NAS_SUBDIR): the map tiles and GeoInt volume fc-nas-medsat-ro
  Night Light reads the other share:  make_nas_volume.py <nas.env> fc-nas2-medsat-ro nets_2 Medium_Satellite_Image
"""
import subprocess, sys
kv = dict(l.strip().split("=", 1) for l in open(sys.argv[1]) if "=" in l and not l.startswith("#"))
name = sys.argv[2]
opts = f"ro,username={kv['NAS_USER']},password={kv['NAS_PASSWORD']},vers=3.0,uid=1001,gid=1001,file_mode=0444,dir_mode=0555"
share = sys.argv[3] if len(sys.argv) > 3 else kv["NAS_SHARE"]
subdir = sys.argv[4] if len(sys.argv) > 4 else kv["NAS_SUBDIR"]
dev = f"//{kv['NAS_HOST']}/{share}/{subdir}"
r = subprocess.run(["docker", "volume", "create", "--driver", "local", "--opt", "type=cifs", "--opt", "device=" + dev,
                    "--opt", "o=" + opts, name], capture_output=True, text=True)
print("volume:", (r.stdout.strip() or r.stderr.strip()[:200]).replace(kv["NAS_PASSWORD"], "***"))
