import os

def find_source_roots(root="."):
    source_roots = []
    for dirpath, dirnames, _ in os.walk(root):
        if os.path.basename(dirpath) == "py" and os.path.basename(os.path.dirname(dirpath)) == "src":
            source_roots.append(os.path.abspath(dirpath))
    return source_roots

def write_env_file(paths, env_path=".env"):
    with open(env_path, "w") as f:
        f.write("PYTHONPATH=" + os.pathsep.join(paths) + "\n")

if __name__ == "__main__":
    roots = find_source_roots()
    write_env_file(roots)
    print(f"Found {len(roots)} source roots. .env file updated.")
