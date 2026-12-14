"""Run the host chunker and copy its fresh output to the monitored run."""
import shutil
import subprocess
import sys
import time
from pathlib import Path


def main():
    output = Path('app/document_processing/output/chunks.json')
    started = time.time_ns()
    subprocess.run([sys.executable, '-m', 'app.document_processing.chunk'], check=True)
    if not output.is_file() or output.stat().st_mtime_ns < started:
        raise RuntimeError('Chunker did not produce a fresh chunks.json')
    shutil.copyfile(output, sys.argv[1])


if __name__ == '__main__':
    main()
