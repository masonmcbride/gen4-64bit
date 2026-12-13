/* No CRT activation: mutable game state and original initializers are explicit.
 */
__declspec(dllexport)
__attribute__((section(".ntrdata"))) int overlay_initialized = 0x12345678;
__declspec(dllexport) __attribute__((section(".ntrbss"))) int overlay_bss;
static void initialize(void) { ++overlay_bss; }
/* lld merges .CRT into .rdata. Export explicit sorted bounds so inspection
 * can reject automatic initializers after the PE section names are lost. */
__declspec(dllexport) __attribute__((
    section(".CRT$XAA"))) void (*const HG_OverlayCRTBegin[])(void) = {0};
__declspec(dllexport)
__attribute__((section(".CRT$XZZ"))) void (*const HG_OverlayCRTEnd[])(void) = {
    0};
__attribute__((
    used,
    section(".ntrinit"))) static void (*const original_initializers[])(void) = {
    initialize};
#ifdef GEN4_BAD_OVERLAY
__attribute__((
    used,
    section(".CRT$XCU"))) static void (*const unsupported_constructor)(void) =
    initialize;
#endif
__declspec(dllexport) int overlay_callback(void) {
  return overlay_initialized + overlay_bss;
}
/* A real PE entry point, without CRT or automatic game initialization. */
int __stdcall DllMain(void *module, unsigned reason, void *reserved) {
  (void)module;
  (void)reason;
  (void)reserved;
  return 1;
}
