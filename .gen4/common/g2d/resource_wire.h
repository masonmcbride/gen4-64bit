#ifndef HG_RESOURCE_WIRE_H
#define HG_RESOURCE_WIRE_H
#include <stdint.h>
#include <stddef.h>
/* These are DS records, never host pointers. Parse little-endian scalar fields
 * with the existing decoders; declarations document/assert the disk ABI. */
typedef struct {uint16_t h,w;uint32_t format,mapping,character_format,size,data;} HG_WireNCGR;
typedef struct {uint32_t format,extended,size,data;} HG_WireNCLR;
typedef struct {uint16_t width,height,color,format;uint32_t size;} HG_WireNSCR;
typedef struct {uint16_t count,attributes;uint32_t cells,mapping,transfer,strings,extended;} HG_WireNCER;
typedef struct {uint16_t oams,attributes;uint32_t data;} HG_WireCell;
typedef struct {uint16_t sequences,frames;uint32_t sequence_array,frame_array,contents,strings,extended;} HG_WireNANR;
typedef struct {uint16_t frames,loop;uint32_t type,mode,array;} HG_WireSequence;
typedef struct {uint32_t content;uint16_t duration,pad;} HG_WireFrame;
typedef struct {uint16_t count,pad;uint32_t cells,hierarchy,strings,extended;} HG_WireNMCR;
typedef struct {uint16_t nodes,animations;uint32_t hierarchy;} HG_WireMultiCell;
typedef struct {uint8_t type;int8_t linefeed;uint16_t alternate;uint8_t widths[3],encoding;uint32_t glyph,width,map;} HG_WireFINF;
_Static_assert(sizeof(HG_WireNCGR)==24 && offsetof(HG_WireNCGR,data)==20,"NCGR wire ABI");
_Static_assert(sizeof(HG_WireNCLR)==16 && offsetof(HG_WireNCLR,data)==12,"NCLR wire ABI");
_Static_assert(sizeof(HG_WireNSCR)==12,"NSCR wire ABI");
_Static_assert(sizeof(HG_WireNCER)==24 && sizeof(HG_WireCell)==8,"NCER wire ABI");
_Static_assert(sizeof(HG_WireNANR)==24 && sizeof(HG_WireSequence)==16 && sizeof(HG_WireFrame)==8,"NANR/NMAR wire ABI");
_Static_assert(sizeof(HG_WireNMCR)==20 && sizeof(HG_WireMultiCell)==8,"NMCR wire ABI");
_Static_assert(sizeof(HG_WireFINF)==20,"NFTR FINF wire ABI");
#endif
