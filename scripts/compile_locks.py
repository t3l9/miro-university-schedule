"""Regenerate locks in dependency order, using the separate pinned tools environment."""
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]


def main():
    from scripts.check_python import check_python
    check_python()
    for profile in ('runtime','test','browser','lock-tools'):
        subprocess.run([sys.executable,'-m','piptools','compile','--generate-hashes','--allow-unsafe',
            '--strip-extras','--no-header','--no-annotate','--no-emit-index-url','--no-emit-trusted-host',
            '--output-file',f'requirements/{profile}.txt',f'requirements/{profile}.in'],cwd=ROOT,check=True)


if __name__=='__main__':
    sys.path.insert(0,str(ROOT))
    main()
