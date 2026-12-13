"""Capture one native 3D submission without executing functions in the game.

In the existing, paused ARM64 LLDB session:
  command script import /absolute/path/to/tools/capture_graphics_lldb.py
  hg-capture
  continue

The one-shot breakpoint automatically resumes after writing the capture.
"""
import json
import shlex
import struct
from pathlib import Path

import lldb

_capture_directory = Path(__file__).resolve().parents[1]/"build/game/graphics-capture"


def _read(process, address, size):
    error = lldb.SBError()
    data = process.ReadMemory(address, size, error)
    if error.Fail() or len(data) != size:
        raise RuntimeError(f"Cannot read {size} bytes at {address:#x}: {error}")
    return data


def _symbol(target, name):
    matches = target.FindSymbols(name, lldb.eSymbolTypeData)
    for index in range(matches.GetSize()):
        address = matches.GetContextAtIndex(index).GetSymbol().GetStartAddress()
        loaded = address.GetLoadAddress(target)
        if loaded != lldb.LLDB_INVALID_ADDRESS:
            return loaded
    raise RuntimeError(f"Data symbol not found: {name}")


def capture(frame, location, _):
    # LLDB's one-shot deletion depends on a visible stop. This callback
    # resumes automatically, so disable explicitly before doing any reads.
    location.GetBreakpoint().SetEnabled(False)
    try:
        process = frame.GetThread().GetProcess()
        target = process.GetTarget()
        args = [frame.FindRegister(f"x{i}").GetValueAsUnsigned() for i in range(7)]
        vertices, vertex_count, draws, draw_count, vram, vram_size, registers = args
        if vertex_count > 6144*8 or draw_count > 2048 or vram_size != 0xa4000:
            raise RuntimeError(f"Unexpected submission sizes: {args}")
        output = _capture_directory
        output.mkdir(parents=True, exist_ok=True)
        metadata = dict(version=1, byte_order="little", vertex_stride=48,
                        draw_stride=32, vertex_count=vertex_count, draw_count=draw_count,
                        process_id=process.GetProcessID(), registers={}, unavailable=[])
        for name, address, size in (("vertices", vertices, vertex_count*48),
                                    ("draws", draws, draw_count*32),
                                    ("vram", vram, vram_size),
                                    ("registers", registers, 304)):
            (output/f"{name}.bin").write_bytes(_read(process, address, size) if size else b"")
        ports = {"s_reg_G3X_DISP3DCNT": 2, "s_reg_G3X_CLRIMAGE_OFFSET": 2,
                 **{f"s_reg_G3X_EDGE_COLOR_{i}": 4 for i in range(4)}}
        for name, size in ports.items():
            try:
                value = _read(process, _symbol(target, name), size)
                metadata["registers"][name] = int.from_bytes(value, "little")
            except RuntimeError as error:
                metadata["unavailable"].append(str(error))
        (output/"capture.json").write_text(json.dumps(metadata, indent=2)+"\n")
        if not metadata["unavailable"]:
            (output/"ports.bin").write_bytes(struct.pack("<6I",*(metadata["registers"][name] for name in ports)))
        print(f"Graphics capture saved: {output} ({vertex_count} vertices, {draw_count} draws)")
    except Exception as error:
        print(f"Graphics capture failed: {error}")
    return False


def arm(debugger, command, result, _):
    global _capture_directory
    arguments = shlex.split(command)
    if len(arguments) > 1:
        result.SetError("Usage: hg-capture [output-directory]")
        return
    if arguments:
        _capture_directory = Path(arguments[0]).resolve()
    target = debugger.GetSelectedTarget()
    if not target.IsValid() or not target.GetTriple().startswith("arm64"):
        result.SetError("Select the native ARM64 HeartGold target first.")
        return
    functions = target.FindFunctions("HG_G3SubmitShared", lldb.eFunctionNameTypeAuto)
    if functions.GetSize() != 1:
        result.SetError("Expected one HG_G3SubmitShared entry point.")
        return
    context = functions.GetContextAtIndex(0)
    function = context.GetFunction()
    # Break at the exact ABI entry, before the prologue can reuse x0..x6.
    address = (function.GetStartAddress() if function.IsValid()
               else context.GetSymbol().GetStartAddress())
    breakpoint = target.BreakpointCreateBySBAddress(address)
    breakpoint.SetOneShot(True)
    breakpoint.SetScriptCallbackFunction(__name__+".capture")
    result.AppendMessage("One-frame capture armed. Continue the game; it will resume automatically after capture.")


def __lldb_init_module(debugger, _):
    debugger.HandleCommand("command script add -f "+__name__+".arm hg-capture")
