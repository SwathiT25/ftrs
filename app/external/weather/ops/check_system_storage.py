import os

def get_dir_size(path):
    total = 0
    try:
        with os.scandir(path) as it:
            for entry in it:
                try:
                    if entry.is_file(follow_symlinks=False):
                        total += entry.stat(follow_symlinks=False).st_size
                    elif entry.is_dir(follow_symlinks=False):
                        total += get_dir_size(entry.path)
                except (PermissionError, FileNotFoundError, OSError):
                    pass
    except (PermissionError, FileNotFoundError, OSError):
        pass
    return total

folders = [
    r'C:\$Windows.~WS',
    r'C:\$Recycle.Bin',
    r'C:\Windows\SoftwareDistribution\Download',
    r'C:\Windows\Temp',
    r'C:\ProgramData\Package Cache',
    r'C:\Users\LENOVO\Downloads',
    r'C:\Users\LENOVO\.vscode',
    r'C:\Users\LENOVO\.vscode\extensions',
]

for p in folders:
    if os.path.exists(p):
        sz = get_dir_size(p)
        print(f"{p:45s}: {sz / (1024**3):.2f} GB ({sz / (1024**2):.1f} MB)")
