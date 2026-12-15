/* Synthetic native image. Only the explicit overlay initializer may run. */
#ifdef _WIN32
#define API __declspec(dllexport)
#define STATE __attribute__((section(".ntrdata")))
#define ZERO __attribute__((section(".ntrbss")))
#define INIT ".ntrinit"
#else
#define API
#define STATE
#define ZERO
#define INIT "__DATA_CONST,__ntr_sinit"
#endif

API STATE int overlay_initialized = 0x12345678;
API ZERO int overlay_bss;
static ZERO void (*observer)(void);

static void initialize(void)
{
    ++overlay_bss;
    if (observer) observer();
}

__attribute__((used, section(INIT))) static void (*const initializers[])(void) = {initialize};
API void overlay_set_observer(void (*callback)(void)) { observer = callback; }
API void overlay_destructor(void *object) { (void)object; if (observer) observer(); }
API int overlay_callback(void) { return overlay_initialized + overlay_bss; }
API const struct { int (*callback)(void); } overlay_template = {overlay_callback};

#ifdef _WIN32
/* The PE linker merges CRT records into read-only data. Expose their bounds. */
API __attribute__((section(".CRT$XAA"))) void (*const HG_OverlayCRTBegin[])(void) = {0};
API __attribute__((section(".CRT$XZZ"))) void (*const HG_OverlayCRTEnd[])(void) = {0};
#ifdef GEN4_BAD_OVERLAY
__attribute__((used, section(".CRT$XCU"))) static void (*const unsupported_constructor)(void) = initialize;
#endif
int __stdcall DllMain(void *module, unsigned reason, void *reserved)
{
    (void)module;
    (void)reason;
    (void)reserved;
    return 1;
}
#elif defined(GEN4_BAD_OVERLAY)
__attribute__((constructor)) static void automatic_initialize(void)
{
    /* Keep the loader-visible constructor even when optimizing static data. */
    volatile int *value = &overlay_bss;
    ++*value;
}
#endif
