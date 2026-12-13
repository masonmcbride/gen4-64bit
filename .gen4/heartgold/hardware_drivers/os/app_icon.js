// Give the artwork a transparent margin inside the system's icon canvas.
ObjC.import('AppKit');
function run(args) {
    const source = $.NSImage.alloc.initWithContentsOfFile(args[0]);
    if (!source || source.size.width <= 0 || source.size.height <= 0)
        throw new Error('Cannot load HeartGold icon');
    const canvas = 512;
    const scale = (canvas * 0.78) / Math.max(source.size.width, source.size.height);
    const width = source.size.width * scale;
    const height = source.size.height * scale;
    const icon = $.NSImage.alloc.initWithSize($.NSMakeSize(canvas, canvas));
    icon.lockFocus;
    source.drawInRectFromRectOperationFraction(
        $.NSMakeRect((canvas-width)/2, (canvas-height)/2, width, height),
        $.NSZeroRect, $.NSCompositingOperationSourceOver, 1);
    icon.unlockFocus;
    if (!$.NSWorkspace.sharedWorkspace.setIconForFileOptions(icon, args[1], 0))
        throw new Error('Cannot set HeartGold executable icon');
    return 'HeartGold icon: artwork inset to 78% of the canvas';
}
