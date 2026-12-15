/* SPDX-License-Identifier: MIT */
#include "../common/runtime/ntr_native.h"
#include <nitro/math/qsort.h>
#include <nitro/math/crc.h>
#include <nitro/os/common/systemCall.h>
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#ifdef GEN4_TEST_GEOMETRY
#include <simulator/g3_native_math.h>
#include <limits.h>

static uint32_t random_state=0x914f321;
static int32_t rnd(void) { random_state^=random_state<<13;random_state^=random_state>>17;random_state^=random_state<<5;int32_t v;memcpy(&v,&random_state,4);return v; }
/* Independent wide-integer oracle, including values that overflow signed 64.
 * Taking low 32 bits AFTER the sum/shift differs from FX_Mul rounding. */
static int32_t oracle(__int128 n) { uint32_t u=(uint32_t)(n>>12);int32_t v;memcpy(&v,&u,4);return v; }
static void check_geometry(void)
{
    G3NativeMatrix a[16],b[16],out[16];
    for(unsigned n=0;n<16;++n)for(unsigned i=0;i<4;++i)for(unsigned j=0;j<4;++j){a[n].m[i][j]=rnd();b[n].m[i][j]=rnd();}
    G3Native_MultiplyScalar(out,a,b,16);
    for(unsigned n=0;n<16;++n)for(unsigned r=0;r<4;++r)for(unsigned c=0;c<4;++c){
        __int128 sum=0;for(unsigned k=0;k<4;++k)sum+=(__int128)a[n].m[r][k]*b[n].m[k][c];
        assert(out[n].m[r][c]==oracle(sum));
    }
    G3Native_MultiplyScalar(a,a,b,16);assert(!memcmp(a,out,sizeof(a)));
    G3NativeMatrix identity;G3Native_Identity(&identity);
    G3NativeVector vertices[128],expected[128];
    for(unsigned n=0;n<128;++n)for(unsigned i=0;i<4;++i)vertices[n].v[i]=rnd();
    G3Native_TransformScalar(expected,vertices,128,&identity);assert(!memcmp(vertices,expected,sizeof(vertices)));
    identity.m[3][0]=4096;identity.m[0][1]=8192;
    G3NativeVector v={{4096,8192,12288,4096}};
    G3Native_TransformScalar(&v,&v,1,&identity);
    assert(v.v[0]==8192&&v.v[1]==16384&&v.v[2]==12288&&v.v[3]==4096);
    G3NativeVertex triangle[3]={0},clipped[12];
    for(unsigned i=0;i<3;++i){triangle[i].position[3]=4096;triangle[i].color[0]=31;}
    triangle[0].position[0]=-8192;triangle[1].position[0]=2048;triangle[2].position[1]=2048;
    int n=G3Native_ClipScalar(clipped,12,triangle,3,1);assert(n==4);
    for(int i=0;i<n;++i){for(unsigned c=0;c<3;++c)assert(clipped[i].position[c]>=-clipped[i].position[3]&&clipped[i].position[c]<=clipped[i].position[3]);assert(clipped[i].color[0]==31);}
    triangle[0].position[2]=8192;assert(G3Native_ClipScalar(clipped,12,triangle,3,0)==0);
    assert(G3Native_ClipScalar(clipped,2,triangle,3,1)==-1);
    // An edge ending exactly on any clip plane contributes that endpoint
    // once, not twice. Duplicates can turn a visible polygon's cull test zero.
    for(unsigned axis=0;axis<3;++axis)for(int sign=-1;sign<=1;sign+=2) {
        G3NativeVertex v[3]={0};
        for(unsigned i=0;i<3;++i){v[i].position[3]=4096;v[i].color[0]=31;}
        v[0].position[axis]=sign*8192;v[1].position[axis]=sign*4096;
        v[2].position[(axis+1)%3]=4096;
        int count=G3Native_ClipScalar(clipped,12,v,3,1);assert(count==3);
        for(int i=0;i<count;++i) {
            assert(memcmp(clipped[i].position,clipped[(i+1)%count].position,sizeof clipped[i].position));
            assert(clipped[i].color[0]==31);
        }
    }
    G3NativeLighting lights={0};lights.enabled=1;lights.diffuse[0]=31;lights.color[0][0]=31;lights.direction[0][2]=-512;
    G3NativeVector normal={{0,0,511,0}};uint8_t rgb[1][3];
    G3Native_LightScalar(rgb,&normal,1,&lights);assert(rgb[0][0]==29&&rgb[0][1]==0&&rgb[0][2]==0);
    normal.v[2]=-511;G3Native_LightScalar(rgb,&normal,1,&lights);assert(rgb[0][0]==0);
    puts("native G3 matrix/transform batch, overflow, clipping and lighting passed");
}
#endif

static unsigned char *array;
static size_t count, stride, calls;
static int trace;
static const unsigned char expected[][2] = {{1,2}, {0,2}, {3,2}, {3,1}};
static int compare(const void *a, const void *b)
{
    const unsigned char *x = a, *y = b;
    assert(x >= array && x < array + count * stride);
    assert(y >= array && y < array + count * stride);
    assert((size_t)(x-array) % stride == 0 && (size_t)(y-array) % stride == 0);
    if (trace) {
        assert(calls < sizeof(expected)/sizeof(expected[0]));
        assert(x[1] == expected[calls][0] && y[1] == expected[calls][1]);
    }
    ++calls;
    /* Non-unit magnitudes exercise sign, not equality with +/-1. */
    return x[0] < y[0] ? -17 : x[0] > y[0] ? 23 : 0;
}

static void check_qsort(void)
{
    _Static_assert(sizeof(u32) == 4 && sizeof(s32) == 4, "SDK word ABI");
    MATHCompareFunc callback = compare; /* No function-pointer conversion. */
    unsigned char scratch[42];
    memset(scratch, 0xa5, sizeof(scratch));
    MATH_QSort(NULL, 0, 0, callback, NULL);
    unsigned char single = 7;
    MATH_QSort(&single, 1, 1, callback, scratch + 1);
    assert(single == 7 && calls == 0);
    /* Source-derived trace: width=3 -> bit_length=2, pivot index=2.
     * The final equal-key IDs prove the assembly's intentionally unstable order. */
    for (int work = 0; work != 2; ++work) {
        unsigned char duplicate[][3] = {{2,0,91},{1,1,92},{2,2,93},{1,3,94}};
        array = &duplicate[0][0]; count = 4; stride = 3; calls = 0; trace = 1;
        MATH_QSort(array, count, stride, callback, work ? scratch + 1 : NULL);
        const unsigned char result[][3] = {{1,3,94},{1,1,92},{2,2,93},{2,0,91}};
        assert(memcmp(duplicate, result, sizeof(result)) == 0 && calls == 4);
    }
    trace = 0;
    /* Byte and word swaps, odd/misaligned widths, duplicates, sorted/reverse
     * and equal inputs; larger counts stress the private pending-range stack. */
    unsigned char storage[4096 * 12 + 1];
    const unsigned widths[] = {1,2,3,4,5,12};
    for (unsigned w = 0; w < sizeof(widths)/sizeof(widths[0]); ++w)
    for (unsigned n = 2; n <= 4096; n *= 2)
    for (unsigned pattern = 0; pattern < 4; ++pattern)
    for (int work = 0; work < 2; ++work) {
        unsigned before[256] = {0}, after[256] = {0};
        array = storage + 1; count = n; stride = widths[w]; calls = 0;
        uint32_t rng = 12345;
        for (unsigned i = 0; i < n; ++i) {
            rng = rng * 1664525u + 1013904223u;
            unsigned char key = pattern == 0 ? rng >> 24 : pattern == 1 ? i * 255u / n : pattern == 2 ? 255u-i*255u/n : 42;
            ++before[key];
            memset(array + i * stride, key, stride);
        }
        MATH_QSort(array, n, stride, callback, work ? scratch + 1 : NULL);
        assert(calls > 0);
        for (unsigned i = 0; i < n; ++i) {
            unsigned char key = array[i * stride];
            ++after[key];
            if (i) assert(array[(i-1)*stride] <= key);
            for (unsigned j = 1; j < stride; ++j) assert(array[i*stride+j] == key);
        }
        assert(memcmp(before, after, sizeof(before)) == 0);
    }
    for (size_t i = 0; i < sizeof(scratch); ++i) assert(scratch[i] == 0xa5);
    puts("native QSort: ordering, comparator trace, widths and scratch passed");
}

static int check_crc(void)
{
    const char input[] = "123456789";
    MATHCRC16Table table;
    MATH_CRC16CCITTInitTable(&table);
    assert(MATH_CalcCRC16CCITT(&table, input, sizeof(input) - 1) == 0x29B1);

    MATHCRC16Context context;
    MATH_CRC16CCITTInit(&context);
    MATH_CRC16CCITTUpdate(&table, &context, input, 4);
    MATH_CRC16CCITTUpdate(&table, &context, input + 4, 5);
    assert(MATH_CRC16CCITTGetHash(&context) == 0x29B1);
    return 0;
}

static void check_arithmetic(void)
{
    assert(_ll_udiv(UINT64_MAX, 0) == UINT64_MAX);
    assert(_ll_udiv(UINT64_MAX, 3) == UINT64_MAX / 3);
    assert(_f_ulltof(16777217) == 16777216.0f);
    assert(_f_ulltof(16777219) == 16777220.0f);
    assert(_f_ulltof(UINT64_MAX) == 0x1p64f);

    float invalid = _fdiv(0, 0);
    uint32_t bits;
    memcpy(&bits, &invalid, sizeof bits);
    assert(bits == 0x7fffffff);
    assert(_fdiv(0x1p-126f, 0x1p23f) == 0x1p-149f);
    assert(_fdiv(3, 2) == 1.5f);
}

int main(int argc, char **argv)
{
    if (argc != 2) return 2;
#ifdef GEN4_TEST_GEOMETRY
    if (!strcmp(argv[1], "geometry")) {
        check_geometry();
        return 0;
    }
#endif
    check_arithmetic();
    // Probe both ends of every interval, including zero and UINT32_MAX.
    for (u32 n = 0; n <= UINT16_MAX; ++n) {
        assert(SVC_Sqrt(n * n) == n);
        assert(SVC_Sqrt(n * n + 2 * n) == n);
    }
    if (!strcmp(argv[1], "crc")) return check_crc();
    if (strcmp(argv[1], "qsort")) return 2;
    check_qsort();
    return 0;
}
