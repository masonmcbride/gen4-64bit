#pragma once
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/* The saved game format remains arrays of 16-bit game character IDs. */
uint32_t HG_TextUnicode(uint16_t code);
uint32_t HG_TextRead(const uint16_t **text);
int HG_TextEncode(const char *utf8, uint16_t *out, size_t capacity);
int HG_TextDecode(const uint16_t *text, char *out, size_t capacity);
int HG_TextGlyph(uint32_t scalar, unsigned height, unsigned fixed_width, uint8_t tiles[64], uint8_t *width);
int HG_TextCodeWidth(uint16_t code, unsigned height, unsigned fixed_width); /* -1 when unavailable. */
int HG_TextValid(uint16_t code);
struct FontData;
struct GlyphInfo;
int HG_FontDataUnicode(struct FontData *font, uint32_t scalar, struct GlyphInfo *glyph);
struct GlyphInfo *HG_FontUnicodeGlyph(uint8_t font_id, uint32_t scalar);
void HG_NameBegin(const uint16_t *name, unsigned max_units);
void HG_NameEnd(void);
void HG_NameSync(const uint16_t *name, unsigned units);
int HG_NameActive(void);
int HG_NameTake(uint16_t *name, unsigned capacity);
int HG_NameQueue(const char *utf8); /* Commit text to the active game name screen. */
void HG_NameEdit(void);
void HG_NamePaste(void);
#ifdef __cplusplus
}
#endif
