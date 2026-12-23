"""DS file tables, ARM9 overlay payloads, archive members and resource images."""

import hashlib
import json
from pathlib import Path, PurePosixPath
import struct
import tempfile

from compilation import file_sha256


def arm9_overlay_table(table):
    """Each original ARM9 overlay has one table slot and one distinct FAT payload."""
    entry = struct.Struct('<8I')
    if not table or len(table) % entry.size:
        raise ValueError('ARM9 overlay table must contain complete 32-byte records')
    records = list(entry.iter_unpack(table))
    files = set()
    for index, (overlay, _, _, _, _, _, file_id, _) in enumerate(records):
        if overlay != index:
            raise ValueError(f'Overlay record {index} has ID {overlay}')
        if file_id in files:
            raise ValueError(f'Overlay FAT file {file_id} reused')
        files.add(file_id)
    return records


def read_arm9_overlays(rom):
    """Resolve each overlay through its original FAT entry in a DS image."""
    size = rom.stat().st_size
    with rom.open('rb') as stream:
        def read(start, length):
            if start + length > size:
                raise ValueError('Cartridge range outside image')
            stream.seek(start)
            data = stream.read(length)
            if len(data) != length:
                raise ValueError('Truncated cartridge')
            return data

        fat, length, table, count = struct.unpack('<4I', read(0x48, 16))
        if length % 8:
            raise ValueError('Invalid FAT length')
        entries = list(struct.iter_unpack('<II', read(fat, length)))
        overlays = []
        for record in arm9_overlay_table(read(table, count)):
            file_id = record[6]
            if file_id >= len(entries):
                raise ValueError(f'Unknown overlay FAT entry {file_id}')
            start, end = entries[file_id]
            if end < start:
                raise ValueError(f'Reversed overlay FAT entry {file_id}')
            overlays.append((record, read(start, end - start)))
        return overlays


def filename_table(entries, first_file_id=0):
    # The root descriptor stores the directory count in its parent field.
    directories = {PurePosixPath(): 0}
    files = [[]]
    children = [[]]
    parents = [0]
    for index, entry in enumerate(entries):
        path = PurePosixPath(entry['path'])
        if path.is_absolute() or '..' in path.parts or not path.name:
            raise ValueError('Invalid NitroFS path')
        for parent in reversed(path.parents[:-1]):
            if parent not in directories:
                owner = directories[parent.parent]
                number = len(directories)
                directories[parent] = number
                children[owner].append((parent.name, number))
                parents.append(0xf000 | owner)
                files.append([])
                children.append([])
        files[directories[path.parent]].append((path.name, index))
    count = len(directories)
    if count > 4096:
        raise ValueError('NitroFS directory limit exceeded')
    parents[0] = count
    table = bytearray(8 * count)
    ordered = []

    def write_name(name, flag):
        raw = name.encode('ascii')
        if not 0 < len(raw) < 128:
            raise ValueError('NitroFS name length')
        table.append(flag | len(raw))
        table.extend(raw)

    for index, parent in enumerate(parents):
        struct.pack_into('<IHH', table, index * 8, len(table), first_file_id + len(ordered), parent)
        for name, member in files[index]:
            write_name(name, 0)
            ordered.append(member)
        for name, child in children[index]:
            write_name(name, 0x80)
            table.extend(struct.pack('<H', 0xf000 | child))
        table.append(0)
    return bytes(table), ordered, count


def crc16(data):
    value = 0xffff
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ (0xa001 if value & 1 else 0)
    return value


def write_cartridge(entries, output, manifest, overlay_spec, *, code, schema, revision=0,
                    native_overlays=(), input_sha256=None, source_root=None):
    if len(code) != 6:
        raise ValueError('The game and maker codes must occupy six bytes')
    # Native images still need FS overlay descriptors for the game's region
    # overlap checks. Their file IDs resolve to empty ranges, never to ARM code.
    first_file_id = len(native_overlays)
    fnt, order, directories = filename_table(entries, first_file_id)
    overlay_table, overlay_files = b'', []
    if native_overlays:
        if overlay_spec is not None:
            raise ValueError('Cannot mix native overlay descriptors and ROM overlays')
        overlay_table = b''.join(struct.pack('<8I', i, base, size, bss, base, base, i, 0)
                                 for i, (base, size, bss) in enumerate(native_overlays))
    elif overlay_spec is not None:
        overlay_table, overlay_files = load_arm9_overlays(overlay_spec, len(order))
    fat_offset = (512 + len(fnt) + 3) & ~3
    files = [dict(**entries[index], manifest_index=index, file_id=file_id)
             for file_id, index in enumerate(order, first_file_id)]
    files.extend(dict(**item, manifest_index=None) for item in overlay_files)
    fat_count = first_file_id + len(files)
    end_fat = fat_offset + 8 * fat_count
    overlay_offset = end_fat if overlay_table else 0
    payload = end_fat + len(overlay_table)
    # Resolve every required resource before publishing either output.
    records = []
    for item in files:
        size = Path(item['source']).stat().st_size
        records.append(dict(**item, size=size, rom_start=payload, rom_end=payload + size))
        payload = (payload + size + 3) & ~3
    header = bytearray(512)
    header[12:18] = code
    header[0x1e] = revision
    if overlay_table:
        struct.pack_into('<II',header,0x50,overlay_offset,len(overlay_table))
    struct.pack_into('<IIII',header,0x40,512,len(fnt),fat_offset,fat_count*8)
    struct.pack_into('<I',header,0x80,records[-1]['rom_end'] if records else payload)
    struct.pack_into('<H',header,0x15e,crc16(header[:0x15e]))
    output.parent.mkdir(parents=True,exist_ok=True)
    pending = tempfile.NamedTemporaryFile(dir=output.parent, prefix=output.name + '.', delete=False)
    temporary = Path(pending.name)
    try:
        with pending as stream:
            stream.write(header)
            stream.write(fnt)
            stream.write(bytes(fat_offset-stream.tell()))
            stream.write(struct.pack('<II', end_fat, end_fat) * first_file_id)
            for row in records:
                stream.write(struct.pack('<II',row['rom_start'],row['rom_end']))
            if overlay_table:
                stream.write(bytes(overlay_offset-stream.tell()))
                stream.write(overlay_table)
            for row in records:
                stream.write(bytes(row['rom_start']-stream.tell()))
                digest=hashlib.sha256()
                with Path(row['source']).open('rb') as source:
                    for block in iter(lambda: source.read(1024 * 1024), b''):
                        digest.update(block)
                        stream.write(block)
                if stream.tell() != row['rom_end']:
                    raise ValueError('Resource changed during serialization')
                row['sha256']=digest.hexdigest()
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    report=dict(schema=schema,retail_rom_equivalent=False,retail_file_ids_verified=False,
        image=str(output),image_sha256=file_sha256(output),image_bytes=output.stat().st_size,
        fnt_offset=512,fnt_size=len(fnt),fat_offset=fat_offset,fat_size=fat_count*8,
        arm9_overlay_offset=overlay_offset,arm9_overlay_size=len(overlay_table),
        arm9_overlay_spec=str(overlay_spec) if overlay_spec else None,
        directory_count=directories,resource_count=len(entries),
        entries=sorted((r for r in records if r['manifest_index'] is not None),
                       key=lambda e:e['manifest_index']),
        overlay_files=[r for r in records if r['manifest_index'] is None])
    if native_overlays:
        report.update(native_overlay_count=first_file_id, input_sha256=input_sha256)
    if source_root is not None:
        # Staged conversions must not embed temporary working paths in the manifest.
        report['image'] = output.name
        for row in report['entries']:
            row['source'] = Path(row['source']).relative_to(source_root).as_posix()
    manifest.write_text(json.dumps(report,indent=2)+'\n')
    return report


def load_arm9_overlays(spec_path, first_file_id, *, dependencies=None):
    spec_path = Path(spec_path).resolve()
    spec = json.loads(spec_path.read_text())
    if set(spec) != {"table", "table_sha256", "files"}:
        raise ValueError("Overlay spec requires table, table_sha256, files")

    def resolve(name):
        path = (spec_path.parent / name).resolve()
        if not path.is_file():
            raise ValueError(f"Missing original overlay input: {path}")
        if dependencies is not None:
            dependencies.append(str(path))
        return path

    table_path = resolve(spec["table"])
    table = table_path.read_bytes()
    if hashlib.sha256(table).hexdigest() != spec["table_sha256"]:
        raise ValueError("ARM9 overlay table checksum mismatch")

    records = arm9_overlay_table(table)
    if not isinstance(spec["files"], list):
        raise ValueError("Overlay files must be a list")

    files = {}
    for item in spec["files"]:
        if set(item) != {"file_id", "path", "sha256"}:
            raise ValueError("Overlay file requires file_id, path, sha256")
        file_id = item["file_id"]
        if type(file_id) is not int or file_id < first_file_id:
            raise ValueError("Overlay file ID overlaps original NitroFS resources")
        if file_id in files:
            raise ValueError("Duplicate overlay file ID")
        path = resolve(item["path"])
        if file_sha256(path) != item["sha256"]:
            raise ValueError(f"Overlay file {file_id} checksum mismatch")
        files[file_id] = path

    expected = set(range(first_file_id, first_file_id + len(files)))
    if set(files) != expected:
        raise ValueError(
            "Overlay file IDs must be contiguous after NitroFS resource IDs; "
            "cannot silently remap original cartridge file IDs"
        )

    for index, record in enumerate(records):
        if record[6] not in files:
            raise ValueError(f"Overlay {index} refers to unavailable FAT file {record[6]}")
    if len(records) != len(files):
        raise ValueError("Overlay payloads without corresponding table records")

    return table, [
        dict(path=f"__arm9_overlay_file_{file_id}",
             source=str(files[file_id]), file_id=file_id,
             overlay_payload=True)
        for file_id in sorted(files)
    ]



def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def narc_members(data, *, record_size=None):
    """Read original Nitro archives and verify fixed-size banks when requested."""
    require(len(data) >= 16 and data[:4] == b'NARC', 'Invalid NARC header')
    bom, version, length, header, count = struct.unpack_from('<HHIHH', data, 4)
    require(16 <= header <= len(data), 'NARC header bounds')
    chunks = {}
    pos = header
    while pos < len(data):
        require(pos + 8 <= len(data), 'Truncated NARC chunk header')
        tag, size = struct.unpack_from('<4sI', data, pos)
        require(8 <= size <= len(data) - pos and tag not in chunks, f'Invalid NARC chunk {tag!r}')
        chunks[tag] = memoryview(data)[pos+8:pos+size]
        pos += size
    require(b'BTAF' in chunks and b'GMIF' in chunks, 'NARC tables missing')
    fat, payload = chunks[b'BTAF'], chunks[b'GMIF']
    require(len(fat) >= 4, 'Truncated FAT')
    members, reserved = struct.unpack_from('<HH', fat)
    require(4 + members * 8 <= len(fat), 'Truncated FAT member list')
    if record_size is not None:
        require((bom, version, length, header, count) == (0xfffe, 0x100, len(data), 16, 3),
                'Invalid fixed-size archive version or size')
        require(list(chunks) == [b'BTAF', b'BTNF', b'GMIF'] and len(chunks[b'BTNF']) == 8,
                'Invalid fixed-size archive sections')
        require(not reserved and len(fat) == 4 + members * 8, 'Invalid FAT member count')
    cursor = 0
    for index, (start, end) in enumerate(struct.iter_unpack('<II', fat[4:4 + members*8])):
        require(start <= end <= len(payload), f'NARC member {index} outside data')
        if record_size is not None:
            require(start == cursor and end - start == record_size, f'Invalid FAT entry {index}')
        yield bytes(payload[start:end])
        cursor = (end + 3) & ~3
    if record_size is not None:
        require(cursor == len(payload), 'Unexpected payload size or padding')


def lz10(data):
    size = int.from_bytes(data[1:4], 'little')
    require(0 < size <= 16*1024*1024, 'Unreasonable LZ size')
    stream = iter(data[4:])
    out = bytearray()
    try:
        while len(out) < size:
            flags = next(stream)
            for bit in range(7, -1, -1):
                if flags & (1 << bit):
                    a, b = next(stream), next(stream)
                    distance = ((a & 15) << 8 | b) + 1
                    for _ in range((a >> 4) + 3):
                        out.append(out[-distance])
                else:
                    out.append(next(stream))
                if len(out) >= size:
                    require(len(out) == size, 'LZ output overflow')
                    return bytes(out)
    except (StopIteration, IndexError) as exc:
        raise ValueError('Invalid LZ reference or truncated input') from exc
