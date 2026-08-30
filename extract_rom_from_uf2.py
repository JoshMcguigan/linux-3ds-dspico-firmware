#!/usr/bin/env python3
"""
Extract Nintendo DS ROM from DSpico UF2 firmware file.

Based on linker script knowledge:
- Flash starts at 0x10000000
- .boot2 (256 bytes)
- .text (code section)
- .rodata (read-only data, contains .flashdata)
  - .flashdata contains gDefaultRom

The ROM will be a large consecutive block in .rodata after the code.
"""

import struct
import sys
from pathlib import Path

# UF2 format constants
UF2_MAGIC_START0 = 0x0A324655  # "UF2\n"
UF2_MAGIC_START1 = 0x9E5D5157
UF2_MAGIC_END = 0x0AB16F30
UF2_BLOCK_SIZE = 512
UF2_DATA_OFFSET = 0x20

# RP2040 flash base address (from linker script)
FLASH_BASE = 0x10000000

def parse_uf2(uf2_path):
    """Parse UF2 file and return a memory map dictionary."""
    print(f"[*] Parsing UF2 file: {uf2_path}")

    with open(uf2_path, 'rb') as f:
        data = f.read()

    if len(data) % UF2_BLOCK_SIZE != 0:
        print(f"[!] Warning: File size {len(data)} is not a multiple of {UF2_BLOCK_SIZE}")

    num_blocks = len(data) // UF2_BLOCK_SIZE
    print(f"[*] Found {num_blocks} UF2 blocks")

    memory = {}

    for i in range(num_blocks):
        block_offset = i * UF2_BLOCK_SIZE
        block = data[block_offset:block_offset + UF2_BLOCK_SIZE]

        # Parse UF2 block header
        magic_start0, magic_start1, flags, target_addr, payload_size, block_num, total_blocks, file_size_or_family = struct.unpack('<8I', block[0:32])

        # Verify magic numbers
        if magic_start0 != UF2_MAGIC_START0 or magic_start1 != UF2_MAGIC_START1:
            print(f"[!] Warning: Block {i} has invalid magic numbers")
            continue

        # Extract payload
        payload = block[UF2_DATA_OFFSET:UF2_DATA_OFFSET + payload_size]

        # Store in memory map
        for j, byte in enumerate(payload):
            memory[target_addr + j] = byte

        if i == 0:
            print(f"[*] First block target address: 0x{target_addr:08X}")
            print(f"[*] Payload size per block: {payload_size} bytes")
            print(f"[*] Total blocks in UF2: {total_blocks}")

    print(f"[*] Reconstructed {len(memory)} bytes of flash memory")
    return memory

def get_u32(memory, addr):
    """Read a 32-bit little-endian value from memory."""
    bytes_val = bytes(memory.get(addr + i, 0) for i in range(4))
    return struct.unpack('<I', bytes_val)[0]

def find_rom_in_rodata(memory):
    """
    Find the ROM in the .rodata section based on linker script layout.

    Strategy:
    Search through flash memory for valid NDS ROM header.
    The ROM is in .flashdata (within .rodata), which comes after .text.
    Look for aligned positions with valid NDS ROM structure.
    """
    print("[*] Searching for NDS ROM header in flash...")

    min_addr = min(memory.keys())
    max_addr = max(memory.keys())

    print(f"[*] Flash memory range: 0x{min_addr:08X} - 0x{max_addr:08X}")
    print(f"[*] Total size: {len(memory)} bytes ({len(memory) // 1024} KB)")

    # Search for NDS ROM header
    # ROMs can be small (bootloaders ~64KB) or large (games up to 512MB)
    # Search at 16-byte alignment to catch all possibilities

    candidates = []
    search_start = min_addr + 0x1000  # Skip first 4KB (boot2 + vector table)
    search_end = max_addr - 0x8000    # Need at least 32KB for smallest ROM

    print(f"[*] Searching from 0x{search_start:08X} to 0x{search_end:08X}")

    checked = 0
    for addr in range(search_start, search_end, 4):  # 4-byte alignment (ARM)
        if addr not in memory:
            continue

        checked += 1
        if checked % 5000 == 0:
            print(f"[*] Searched {checked} positions...", end='\r')

        try:
            # Read NDS header fields
            arm9_offset = get_u32(memory, addr + 0x20)
            arm7_offset = get_u32(memory, addr + 0x30)
            arm9_entry = get_u32(memory, addr + 0x24)
            arm7_entry = get_u32(memory, addr + 0x34)
            header_rom_size = get_u32(memory, addr + 0x80)

            # Quick validation checks - more lenient for small bootloader ROMs
            if not (0x200 <= arm9_offset < 0x1000000):  # ARM9 offset reasonable
                continue
            if not (0x200 <= arm7_offset < 0x1000000):  # ARM7 offset reasonable
                continue
            if not (0x8000 <= header_rom_size <= 0x20000000):  # ROM size 32KB-512MB
                continue

            # Entry points should be in RAM ranges (0x02000000-0x04000000)
            if not (0x02000000 <= arm9_entry < 0x04000000):
                continue
            if not (0x02000000 <= arm7_entry < 0x04000000):
                continue

            # Check that ARM9/ARM7 are within the stated ROM size
            if arm9_offset >= header_rom_size or arm7_offset >= header_rom_size:
                continue

            # Check if we have enough memory for this ROM
            available_size = max_addr - addr + 1
            if header_rom_size > available_size:
                continue

            # Read game info
            game_title = bytes(memory.get(addr + i, 0) for i in range(12))
            game_code = bytes(memory.get(addr + 0xC + i, 0) for i in range(4))

            # This looks like a valid NDS ROM!
            candidates.append({
                'address': addr,
                'title': game_title,
                'code': game_code,
                'rom_size': header_rom_size,
                'arm9_offset': arm9_offset,
                'arm7_offset': arm7_offset,
                'arm9_entry': arm9_entry,
                'arm7_entry': arm7_entry
            })

            print(f"\n[+] Found valid NDS ROM at 0x{addr:08X}:")
            print(f"    Title: {game_title}")
            print(f"    Code: {game_code}")
            print(f"    ROM Size: 0x{header_rom_size:08X} ({header_rom_size // 1024} KB)")
            print(f"    ARM9: offset=0x{arm9_offset:08X}, entry=0x{arm9_entry:08X}")
            print(f"    ARM7: offset=0x{arm7_offset:08X}, entry=0x{arm7_entry:08X}")

        except Exception as e:
            continue

    print(f"\n[*] Searched {checked} positions total")

    if not candidates:
        print("[!] No valid NDS ROM found!")
        return None

    # Return the first candidate (should only be one)
    if len(candidates) > 1:
        print(f"[*] Found {len(candidates)} candidates, using the first one")

    return candidates[0]

def extract_rom(memory, rom_info, output_path):
    """Extract the ROM from memory and save to file."""
    addr = rom_info['address']
    size = rom_info['rom_size']

    print(f"\n[*] Extracting ROM:")
    print(f"    Address: 0x{addr:08X}")
    print(f"    Size: 0x{size:08X} bytes ({size // 1024} KB)")
    print(f"    Title: {rom_info['title']}")
    print(f"    Code: {rom_info['code']}")

    # Extract ROM data
    rom_data = bytes(memory.get(addr + i, 0xFF) for i in range(size))

    # Write to file
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, 'wb') as f:
        f.write(rom_data)

    print(f"\n[+] ROM extracted successfully to: {output_path}")
    print(f"[+] File size: {len(rom_data)} bytes ({len(rom_data) // 1024} KB)")

    return True

def main():
    if len(sys.argv) < 2:
        print("Usage: python3 extract_rom_from_uf2.py <uf2_file> [output_file]")
        print("Example: python3 extract_rom_from_uf2.py DSpico.uf2 roms/default.nds")
        sys.exit(1)

    uf2_path = Path(sys.argv[1])
    if len(sys.argv) >= 3:
        output_path = Path(sys.argv[2])
    else:
        output_path = Path("roms/default.nds")

    if not uf2_path.exists():
        print(f"[!] Error: File not found: {uf2_path}")
        sys.exit(1)

    print("="*60)
    print("DSpico ROM Extractor")
    print("="*60)
    print()

    # Parse UF2
    memory = parse_uf2(uf2_path)
    print()

    # Find ROM based on linker script layout
    rom_info = find_rom_in_rodata(memory)
    if not rom_info:
        print("[!] Failed to find ROM in UF2 file")
        sys.exit(1)

    # Extract ROM
    if extract_rom(memory, rom_info, output_path):
        print("\n" + "="*60)
        print("[+] SUCCESS: ROM extraction complete!")
        print("="*60)
        return 0
    else:
        print("[!] Extraction failed")
        return 1

if __name__ == "__main__":
    sys.exit(main())
