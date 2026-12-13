"""Optional in-process tinygrad 0.11.0 Metal resolve runtime.

No Tensor conversion, CPU pixel access, new submission queue, or frame copies.
MetalProgram's stock call interface accepts buffers only; this adapter binds the
caller's existing textures to its tinygrad-compiled compute pipeline instead.
Native Metal still owns geometry, hardware-visible readback and composition.
"""
import ctypes
import os
from importlib.metadata import version
from pathlib import Path


def create_backend(source: str, registry_id: int):
    # The game launcher uses DEBUG=release; tinygrad interprets DEBUG as an
    # integer. Isolate Python's lookup during setup without changing native
    # process environment variables or any other thread's C getenv results.
    environment = os.environ
    os.environ = dict(environment)
    os.environ["DEBUG"] = environment.get("HEARTGOLD_TINYGRAD_DEBUG", "0")
    cache = Path(__file__).resolve().parents[2] / "build/game/bootstrap/cache"
    os.environ["XDG_CACHE_HOME"] = str(cache)
    os.environ["CACHEDB"] = str(cache / "tinygrad/cache.db")

    try:
        return _create_backend(source, registry_id)
    finally:
        os.environ = environment


def _create_backend(source: str, registry_id: int):

    if version("tinygrad") != "0.11.0":
        raise RuntimeError("HeartGold's texture adapter requires tinygrad==0.11.0")
    from tinygrad.runtime.ops_metal import (MetalDevice, MetalProgram, msg, objc_id, objc_instance,
                                            to_struct, to_ns_str, libobjc, libdispatch, error_check)


    device = MetalDevice("METAL")
    if msg("registryID", ctypes.c_uint64)(device.sysdevice) != registry_id:
        raise RuntimeError("tinygrad and the native renderer selected different Metal devices")
    class TextureProgram(MetalProgram):
        def __init__(self):
            self.dev, self.name = device, "g3_resolve"
            self.lib = device.compiler.compile_cached(source)
            data = libdispatch.dispatch_data_create(self.lib, len(self.lib), None, None)
            self.library = msg("newLibraryWithData:error:", objc_instance)(
                device.sysdevice, data, ctypes.byref(error := objc_instance()))
            error_check(error)
            self.fxn = msg("newFunctionWithName:", objc_instance)(self.library, to_ns_str(self.name))
            descriptor = msg("new", objc_instance)(libobjc.objc_getClass(b"MTLComputePipelineDescriptor"))
            msg("setComputeFunction:")(descriptor, self.fxn)
            # Stock tinygrad enables ICBs for buffer kernels. Metal texture
            # kernels require direct dispatch; preserve the original bindings.
            msg("setSupportIndirectCommandBuffers:")(descriptor, False)
            self.pipeline_state = msg("newComputePipelineStateWithDescriptor:options:reflection:error:", objc_instance)(
                device.sysdevice, descriptor, 0, None, ctypes.byref(error := objc_instance()))
            error_check(error)

    program = TextureProgram()

    # Resolve these dispatch functions once, outside the frame loop.
    compute = msg("computeCommandEncoder", objc_id)
    pipeline = msg("setComputePipelineState:")
    texture = msg("setTexture:atIndex:")
    buffer = msg("setBuffer:offset:atIndex:")
    dispatch = msg("dispatchThreadgroups:threadsPerThreadgroup:")
    end = msg("endEncoding")
    tile = to_struct(16, 8, 1)
    grids = {}

    def encode(command: int, color: int, attributes: int, output: int,
               registers: int, width: int, height: int):
        # objc_id is a non-owning handle. Native command/resource owners remain
        # alive through command completion; the closure owns the pipeline.
        encoder = compute(objc_id(command))
        if not encoder.value:
            raise RuntimeError("tinygrad resolve could not create a compute encoder")
        try:
            pipeline(encoder, program.pipeline_state)
            texture(encoder, objc_id(color), 0)
            texture(encoder, objc_id(attributes), 1)
            texture(encoder, objc_id(output), 2)
            buffer(encoder, objc_id(registers), 0, 0)
            if (width, height) not in grids:
                grids[width, height] = to_struct((width + 15) // 16, (height + 7) // 8, 1)
            dispatch(encoder, grids[width, height], tile)
        finally:
            end(encoder)
        return True

    return encode
