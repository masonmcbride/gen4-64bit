// Build a macOS iconset from the game's 32-pixel cartridge banner.
// SPDX-License-Identifier: MIT
#import <AppKit/AppKit.h>
#include <initializer_list>

static CGImageRef renderIcon(CGImageRef image, size_t size, CGColorRef border = nullptr)
{
    CGColorSpaceRef rgb = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
    CGContextRef context = CGBitmapContextCreate(nullptr, size, size, 8, 0, rgb,
                                                kCGImageAlphaPremultipliedLast);
    CGColorSpaceRelease(rgb);
    if (!context) return nullptr;
    CGRect bounds = CGRectMake(0, 0, size, size);
    if (border) {
        // Match the rounded tile to the banner's frame. Render the inner 28x28
        // pixels at an integer scale before filtering for the smaller sizes.
        CGRect tile = CGRectInset(bounds, 96, 96);
        CGPathRef outline = CGPathCreateWithRoundedRect(tile, 184, 184, nullptr);
        CGColorRef shadow = CGColorCreateGenericGray(0, 0.25);
        CGContextSaveGState(context);
        CGContextSetShadowWithColor(context, CGSizeMake(0, -12), 24, shadow);
        CGContextSetFillColorWithColor(context, border);
        CGContextAddPath(context, outline);
        CGContextFillPath(context);
        CGContextRestoreGState(context);
        CGColorRelease(shadow);
        CGPathRelease(outline);
        CGPathRef inside = CGPathCreateWithRoundedRect(CGRectInset(tile, 24, 24), 160, 160, nullptr);
        CGContextAddPath(context, inside);
        CGContextClip(context);
        CGPathRelease(inside);
        bounds = CGRectInset(bounds, 64, 64);
    }
    CGContextSetInterpolationQuality(context, border ? kCGInterpolationNone : kCGInterpolationHigh);
    CGContextDrawImage(context, bounds, image);
    CGImageRef result = CGBitmapContextCreateImage(context);
    CGContextRelease(context);
    return result;
}

int main(int argc, char **argv)
{
    @autoreleasepool {
        if (argc != 3) return 1;
        NSData *data = [NSData dataWithContentsOfFile:@(argv[1])];
        NSBitmapImageRep *source = [[NSBitmapImageRep alloc] initWithData:data];
        if (source.pixelsWide != 32 || source.pixelsHigh != 32) {
            fprintf(stderr, "Expected a 32x32 banner in %s\n", argv[1]);
            return 1;
        }
        NSColor *border = [source colorAtX:16 y:0];
        CGImageRef master = renderIcon(source.CGImage, 1024, border.CGColor);
        if (!master) return 1;
        for (int points : {16, 32, 128, 256, 512}) {
            for (int scale : {1, 2}) {
                NSString *name = [NSString stringWithFormat:@"icon_%dx%d%@.png", points, points,
                                                            scale == 2 ? @"@2x" : @""];
                CGImageRef image = renderIcon(master, points * scale);
                if (!image) return 1;
                NSBitmapImageRep *rep = [[NSBitmapImageRep alloc] initWithCGImage:image];
                CGImageRelease(image);
                NSData *png = [rep representationUsingType:NSBitmapImageFileTypePNG properties:@{}];
                if (![png writeToFile:[@(argv[2]) stringByAppendingPathComponent:name] atomically:YES])
                    return 1;
            }
        }
        CGImageRelease(master);
    }
}
