#!/usr/bin/env -S uv run --managed-python --script
"""Exercise the real native-adapted PeerChat receive loop against SOC outcomes."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = ROOT / "upstream/pokeheartgold"
MODULE = ROOT / "cmake/native_sources.py"
spec = importlib.util.spec_from_file_location("native_sources", MODULE)
# native_sources imports sibling adaptation modules through __file__.
import sys
sys.path.insert(0, str(MODULE.parent))
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)

source = (UPSTREAM / "src/chat/chat_socket.c").read_text()
assert "src/chat/chat_socket.c" in native.OVERLAY_NATIVE_SOURCES
adapted = native.adapt("src/chat/chat_socket.c", source, UPSTREAM)
start = adapted.index("void ciSocketThinkRecv(ChatSocket *socket) {")
end = adapted.index("// Sends and receives.", start)
function = adapted[start:end]
assert "HG_NativeGsiLastError() == -6" in function
assert "socket->state = ciDisconnected;" in function
platform_source = (UPSTREAM / "lib/NitroDWC/src/gs_platform.c").read_text()
platform_adapted = native.adapt(
    "lib/NitroDWC/src/gs_platform.c", platform_source, UPSTREAM)
assert platform_adapted.count(
    "int HG_NativeGsiLastError(void) { return ov00_0221B1AC.lastError; }") == 1

# Harness compiles the ORIGINAL receive function with only the native adaptation
# applied; no duplicated replacement loop or original-source modifications.
harness = r'''
#include <assert.h>
#include <stdlib.h>
#include <string.h>
#define ASSERT_SOCKET(a,b,c) ((void)0)
#define ASSERT(a,b,c,d) ((void)0)
#define SOCKET_ERROR (-1)
#define ciConnected 1
#define ciDisconnected 2
typedef int BOOL;
typedef unsigned char u8;
typedef struct { char *data; int length, size; } Buffer;
typedef struct { int handle, state, encrypted, inputCipher; Buffer input; } ChatSocket;
#define gChatStr_ciSocketThinkRecv 0
#define gChatStr_SockConnectStateEqCiConnected 0
static int recv_result, recv_error, readable;
static int get_last_error_count;
static void ciSocketSelect(int fd, BOOL *r, BOOL *w, BOOL *e) {
    (void)fd;(void)w;(void)e;
    *r=readable;
    readable=0;
}
static BOOL ciBufferPreAppend(Buffer *b, int n) {(void)b;(void)n;return 1;}
static int gsSocketRecv(int fd, void *buf, int n, int flags) {
    (void)fd;(void)n;(void)flags;
    if (recv_result > 0) memset(buf, 'A', (size_t)recv_result);
    return recv_result;
}
static int HG_NativeGsiLastError(void) {get_last_error_count++;return recv_error;}
static void gs_crypt(void *p,int n,int *cipher) {(void)p;(void)n;(void)cipher;}
__RECEIVE_FUNCTION__
static void trial(int ready, int result, int error, int expectedState, int expectedLength) {
    char buffer[8193]={0};
    ChatSocket socket={.handle=65538,.state=ciConnected,
                       .input={.data=buffer,.length=0,.size=8192}};
    readable=ready;recv_result=result;recv_error=error;get_last_error_count=0;
    ciSocketThinkRecv(&socket);
    assert(socket.state==expectedState);
    assert(socket.input.length==expectedLength);
    assert(get_last_error_count==(ready && result==-1 ? 1 : 0));
}
int main(void) {
    trial(0,-1,-6,ciConnected,0);    /* Not readable: no recv */
    trial(1,-1,-6,ciConnected,0);    /* Transient EAGAIN */
    trial(1,0,0,ciDisconnected,0);  /* Genuine remote EOF */
    trial(1,-1,-76,ciDisconnected,0);/* Fatal transport failure */
    trial(1,8,0,ciConnected,8);     /* Valid payload */
    return 0;
}
'''
with tempfile.TemporaryDirectory(prefix="hg-peerchat-test-") as tmp:
    path = Path(tmp) / "peerchat_test.c"
    exe = Path(tmp) / "peerchat_test"
    path.write_text(harness.replace("__RECEIVE_FUNCTION__", function))
    subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", str(path), "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True)
print("PASS: native PeerChat recv: no readiness, EAGAIN, EOF, fatal error, payload")
