#!/usr/bin/env -S uv run --managed-python --script
"""Compare native character-code results with calls into the matched ARM9 image."""

import argparse
from pathlib import Path
import struct
import subprocess
import sys

from unicorn import UC_ARCH_ARM, UC_MODE_THUMB, Uc
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
    UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP, UC_CPU_ARM_946,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from ds_code_inventory import function_symbols, matching_sha1


MAIN = 0x02000000
WORK = 0x02400000
RETURN = WORK + 0x1000
REGISTER_ARGS = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("build", type=Path)
    parser.add_argument("native", type=Path)
    args = parser.parse_args()

    expected = next(
        line.split()[0] for line in (args.source / "platinum.us/sbins_shared.sha1").read_text().splitlines()
        if line.endswith(" *main.sbin")
    )
    arm9 = args.build / "main.sbin"
    matching_sha1(arm9, expected)
    code = arm9.read_bytes()
    addresses = {
        name: address for _, address, size, name in function_symbols(args.build / "main.nef", "arm-none-eabi-readelf")
        if name.startswith("CharCode_") and size and MAIN <= address < MAIN + len(code)
    }

    cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    cpu.ctl_set_cpu_model(UC_CPU_ARM_946)
    cpu.mem_map(MAIN, (len(code) + 0xFFF) & ~0xFFF)
    cpu.mem_write(MAIN, code)
    cpu.mem_map(WORK, 0x3000)

    def call(name, *values):
        for register, value in zip(REGISTER_ARGS, values):
            cpu.reg_write(register, value)
        cpu.reg_write(UC_ARM_REG_SP, WORK + 0x3000)
        cpu.reg_write(UC_ARM_REG_LR, RETURN | 1)
        cpu.emu_start(addresses[f"CharCode_{name}"] | 1, RETURN, count=20000)
        if cpu.reg_read(UC_ARM_REG_PC) != RETURN:
            raise RuntimeError(f"CharCode_{name} did not return")
        return cpu.reg_read(UC_ARM_REG_R0)

    def load_codes(address, count):
        return list(struct.unpack(f"<{count}H", cpu.mem_read(address, count * 2)))

    def save_codes(address, *values):
        cpu.mem_write(address, struct.pack(f"<{len(values)}H", *values))

    native = subprocess.check_output([args.native.resolve()], text=True)
    native_results = {line.split()[0]: list(map(int, line.split()[1:])) for line in native.splitlines()}
    source, result, format_arg = WORK + 0x100, WORK + 0x200, WORK + 0x300
    save_codes(source, *native_results.pop("input"))
    copy_end = call("Copy", result, source)
    arm_results = {
        "copy": [(copy_end - result) // 2, call("Length", result), call("Compare", result, source), *load_codes(result, 3)]
    }
    int_end = call("FromInt", result, 12, 2, 3)
    arm_results["digits"] = [(int_end - result) // 2, *load_codes(result, 4)]
    save_codes(format_arg, 0xFFFE, 0x0100, 2, 7, 9, 0xFFFF)
    arm_results["format"] = [
        call("IsFormatArg", format_arg), call("FormatArgType", format_arg),
        call("FormatArgParam", format_arg, 0), call("FormatArgParam", format_arg, 1),
        (call("SkipFormatArg", format_arg) - format_arg) // 2,
    ]
    if native_results != arm_results:
        raise ValueError(f"ARM9 results {arm_results} differ from native results {native_results}")
    print("Matched ARM9 and native charcode output for copying, number formatting and format arguments.")


if __name__ == "__main__":
    main()
