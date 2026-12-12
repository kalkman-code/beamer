#import <Foundation/Foundation.h>
#import <Metal/Metal.h>

#include <cstdio>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

static bool readMetalSource(const char *path, std::string *source) {
    std::ifstream file(path);
    if (!file || !source) return false;
    std::string text((std::istreambuf_iterator<char>(file)), std::istreambuf_iterator<char>());
    size_t start = text.find("static NSString *metalSource(void)");
    if (start == std::string::npos) return false;
    size_t end = text.find("\n}", start);
    if (end == std::string::npos) return false;
    bool inString = false;
    bool escaped = false;
    for (size_t i = text.find('"', start); i != std::string::npos && i < end; ++i) {
        char ch = text[i];
        if (!inString) {
            if (ch == '"') inString = true;
            continue;
        }
        if (escaped) {
            switch (ch) {
                case 'n': source->push_back('\n'); break;
                case 'r': source->push_back('\r'); break;
                case 't': source->push_back('\t'); break;
                default: source->push_back(ch); break;
            }
            escaped = false;
        } else if (ch == '\\') {
            escaped = true;
        } else if (ch == '"') {
            inString = false;
        } else {
            source->push_back(ch);
        }
    }
    return !source->empty();
}

static bool check(bool condition, const char *message) {
    if (!condition) std::fprintf(stderr, "%s\n", message);
    return condition;
}

int main(int argc, char **argv) {
    if (argc != 2) return check(false, "expected the production viewer source path") ? 0 : 1;
    std::string source;
    if (!check(readMetalSource(argv[1], &source), "could not read the production Metal shader")) return 1;
    id<MTLDevice> device = MTLCreateSystemDefaultDevice();
    if (!check(device != nil, "no Metal device is available for the offscreen check")) return 1;
    NSError *error = nil;
    NSString *shader = [NSString stringWithUTF8String:source.c_str()];
    id<MTLLibrary> library = [device newLibraryWithSource:shader options:nil error:&error];
    if (!check(library != nil, "the production Metal shader did not compile")) return 1;
    MTLRenderPipelineDescriptor *pipelineDescriptor = [MTLRenderPipelineDescriptor new];
    pipelineDescriptor.vertexFunction = [library newFunctionWithName:@"vmain"];
    pipelineDescriptor.fragmentFunction = [library newFunctionWithName:@"fmain"];
    pipelineDescriptor.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
    id<MTLRenderPipelineState> pipeline = [device newRenderPipelineStateWithDescriptor:pipelineDescriptor
                                                                                  error:&error];
    if (!check(pipeline != nil, "the production Metal pipeline did not build")) return 1;

    MTLTextureDescriptor *lumaDescriptor = [MTLTextureDescriptor
        texture2DDescriptorWithPixelFormat:MTLPixelFormatR8Unorm width:2 height:2 mipmapped:NO];
    lumaDescriptor.usage = MTLTextureUsageShaderRead;
    id<MTLTexture> luma = [device newTextureWithDescriptor:lumaDescriptor];
    const uint8_t lumaRows[] = {230, 230, 16, 16};
    [luma replaceRegion:MTLRegionMake2D(0, 0, 2, 2) mipmapLevel:0
              withBytes:lumaRows bytesPerRow:2];
    MTLTextureDescriptor *chromaDescriptor = [MTLTextureDescriptor
        texture2DDescriptorWithPixelFormat:MTLPixelFormatRG8Unorm width:2 height:2 mipmapped:NO];
    chromaDescriptor.usage = MTLTextureUsageShaderRead;
    id<MTLTexture> chroma = [device newTextureWithDescriptor:chromaDescriptor];
    const uint8_t chromaRows[] = {128, 128, 128, 128, 128, 128, 128, 128};
    [chroma replaceRegion:MTLRegionMake2D(0, 0, 2, 2) mipmapLevel:0
                withBytes:chromaRows bytesPerRow:4];

    MTLTextureDescriptor *targetDescriptor = [MTLTextureDescriptor
        texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:8 height:8 mipmapped:NO];
    targetDescriptor.usage = MTLTextureUsageRenderTarget;
    targetDescriptor.storageMode = MTLStorageModeShared;
    id<MTLTexture> target = [device newTextureWithDescriptor:targetDescriptor];
    id<MTLCommandQueue> queue = [device newCommandQueue];
    id<MTLCommandBuffer> command = [queue commandBuffer];
    MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor renderPassDescriptor];
    pass.colorAttachments[0].texture = target;
    pass.colorAttachments[0].loadAction = MTLLoadActionClear;
    pass.colorAttachments[0].storeAction = MTLStoreActionStore;
    id<MTLRenderCommandEncoder> encoder = [command renderCommandEncoderWithDescriptor:pass];
    [encoder setRenderPipelineState:pipeline];
    [encoder setFragmentTexture:luma atIndex:0];
    [encoder setFragmentTexture:chroma atIndex:1];
    const float crop[] = {0, 0, 1, 1};
    [encoder setVertexBytes:crop length:sizeof(crop) atIndex:0];
    [encoder drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
    [encoder endEncoding];
    [command commit];
    [command waitUntilCompleted];
    if (!check(command.status == MTLCommandBufferStatusCompleted,
               "the offscreen Metal draw did not complete")) return 1;
    std::vector<uint8_t> pixels(8 * 8 * 4);
    [target getBytes:pixels.data() bytesPerRow:8 * 4
           fromRegion:MTLRegionMake2D(0, 0, 8, 8) mipmapLevel:0];
    uint8_t top = pixels[(1 * 8 + 4) * 4];
    uint8_t bottom = pixels[(6 * 8 + 4) * 4];
    if (!check(top > 200 && bottom < 40,
               "decoded image orientation is inverted: source top must render above source bottom")) return 1;
    return 0;
}
