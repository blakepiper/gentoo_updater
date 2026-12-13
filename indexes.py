"""Disposable, local indexes. Missing or damaged indexes trigger a fresh scan."""
from collections import defaultdict, deque
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import statistics
import tempfile

CACHE = Path('/var/cache/gentoo-updater')


@lru_cache(maxsize=8192)
def package(name):
    cpv = name.split(':', 1)[0]
    try:
        from portage.versions import catpkgsplit
    except ImportError:  # Demo on machines without Portage
        pass
    else:
        parts = catpkgsplit(cpv)
        if parts:
            return '/'.join(parts[:2])
    return re.sub(r'-\d[^-]*(?:-r\d+)?$', '', cpv)


def load(path):
    if path:
        try:
            digest, data = path.read_bytes().split(b'\n', 1)
            if hashlib.sha256(data).hexdigest().encode() == digest:
                return json.loads(data)
        except (OSError, ValueError, RecursionError):
            pass
    return {}


def save(path, value):
    if not path:
        return
    tmp = None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        data = json.dumps(value, separators=(',', ':')).encode()
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(hashlib.sha256(data).hexdigest().encode() + b'\n')
            stream.write(data)
        tmp.replace(path)
    except OSError:
        if tmp:
            tmp.unlink(missing_ok=True)


def timings(path, index=None):
    previous = load(index)
    samples = defaultdict(lambda: deque(maxlen=5))
    starts = {}
    with path.open('rb') as stream:
        st = os.fstat(stream.fileno())
        identity = [st.st_dev, st.st_ino]
        offset = previous.get('offset', 0)

        def boundary(position):
            stream.seek(max(0, position - 256))
            return stream.read(min(256, position)).hex()

        if (previous.get('file') == identity and offset <= st.st_size
                and boundary(offset) == previous.get('boundary')):
            starts = previous['starts']
            for key, values in previous['samples'].items():
                samples[key].extend(values)
            if offset == st.st_size:
                return {key: statistics.median(v) for key, v in samples.items()}
        else:
            offset = 0
        stream.seek(offset)
        pattern = re.compile(rb'(\d+):\s+(>>> emerge|::: completed emerge) \(\d+ of \d+\) (\S+)')
        for line in stream:
            if not line.endswith(b'\n'):
                break  # Read this partial record again next time.
            offset += len(line)
            match = pattern.match(line)
            if not match:
                continue
            t, kind, name = match.groups()
            pkg = name.decode(errors='replace')
            if kind.startswith(b'>'):
                starts[pkg] = int(t)
            elif pkg in starts:
                elapsed = int(t) - starts.pop(pkg)
                if elapsed > 0:
                    samples[package(pkg)].append(elapsed)
        save(index, dict(file=identity, offset=offset, boundary=boundary(offset),
                         starts=starts, samples={k: list(v) for k, v in samples.items()}))
    return {key: statistics.median(v) for key, v in samples.items()}


def manifest_names(repositories, index=None):
    previous = load(index)
    current = {}
    known = set()
    for repo in repositories:
        root = Path(repo.location)
        if not root.is_dir():
            raise ValueError('Repository unavailable ' + str(root))
        for manifest in root.glob('*/*/Manifest'):
            st = manifest.stat()
            stamp = [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]
            key = str(manifest)
            entry = previous.get(key)
            if not entry or entry[0] != stamp:
                names = [os.fsdecode(line.split()[1]) for line in manifest.read_bytes().splitlines()
                         if line.startswith(b'DIST ')]
                entry = [stamp, names]
            current[key] = entry
            known.update(entry[1])
    if len(known) < 20000:
        raise ValueError('Incomplete manifest inventory')
    if current != previous:
        save(index, current)
    return known
