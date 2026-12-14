/* Replay a captured native GX frame through the production Metal renderer. */
#include <nitro.h>
#include <ntr_host.h>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <stdexcept>
#include <string>
#include <vector>

template<class T> static std::vector<T> load(const std::string &path) {
    std::ifstream input(path,std::ios::binary|std::ios::ate);
    if(!input)throw std::runtime_error("Cannot open "+path);
    auto bytes=input.tellg();
    if(bytes<0 || size_t(bytes)%sizeof(T))throw std::runtime_error("Invalid size: "+path);
    std::vector<T> data(size_t(bytes)/sizeof(T));input.seekg(0);
    if(bytes && !input.read(reinterpret_cast<char *>(data.data()),bytes))throw std::runtime_error("Cannot read "+path);
    return data;
}
int main(int argc,char **argv) {
    if(argc!=2){std::fprintf(stderr,"Usage: graphics_replay capture-directory\n");return 2;}
    try {
        static_assert(sizeof(G3NativeVertex)==48 && sizeof(HG_G3Draw)==32 && sizeof(HG_G3Registers)==304);
        const std::string root=argv[1];
        auto vertices=load<G3NativeVertex>(root+"/vertices.bin");
        auto draws=load<HG_G3Draw>(root+"/draws.bin");
        auto vram=load<uint8_t>(root+"/vram.bin");
        auto regs=load<HG_G3Registers>(root+"/registers.bin");
        auto ports=load<uint32_t>(root+"/ports.bin");
        if(regs.size()!=1||ports.size()!=6)throw std::runtime_error("Invalid register capture");
        s_reg_G3X_CLRIMAGE_OFFSET=ports[1];
        s_reg_G3X_EDGE_COLOR_0=ports[2];s_reg_G3X_EDGE_COLOR_1=ports[3];
        s_reg_G3X_EDGE_COLOR_2=ports[4];s_reg_G3X_EDGE_COLOR_3=ports[5];
        std::vector<uint8_t> pixels(256*192*4);
        for(const char *mode:{"normal","noedges","notextures"}) {
            auto rendered=draws;s_reg_G3X_DISP3DCNT=ports[0];
            if(!std::strcmp(mode,"noedges"))s_reg_G3X_DISP3DCNT&=~32;
            if(!std::strcmp(mode,"notextures"))for(auto &draw:rendered)draw.control&=~1u;
            if(!HG_G3Submit(vertices.data(),vertices.size(),rendered.data(),rendered.size(),vram.data(),vram.size(),regs.data())||!HG_G3Readback(pixels.data(),1024))
                throw std::runtime_error("Metal replay failed");
            const std::string base=root+"/replay-"+mode;
            std::ofstream raw(base+".rgba",std::ios::binary);raw.write(reinterpret_cast<const char *>(pixels.data()),pixels.size());
            std::ofstream ppm(base+".ppm",std::ios::binary);ppm<<"P6\n256 192\n255\n";
            unsigned black=0,transparent=0;
            for(size_t i=0;i<pixels.size();i+=4) {
                ppm.write(reinterpret_cast<const char *>(pixels.data()+i),3);
                black+=pixels[i+3] && !pixels[i] && !pixels[i+1] && !pixels[i+2];
                transparent+=!pixels[i+3];
            }
            std::printf("%s: %u opaque black, %u transparent pixels\n",mode,black,transparent);
        }
    } catch(const std::exception &error){std::fprintf(stderr,"%s\n",error.what());return 1;}
}
