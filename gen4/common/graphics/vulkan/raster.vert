#version 450
layout(location=0) in vec4 position;
layout(location=1) in vec4 rgba;
layout(location=0) out vec4 color;
void main() {
    // Metal's positive clip Y points upward within its top-origin framebuffer.
    gl_Position=vec4(position.x,-position.y,position.z,position.w);
    color=rgba;
}
