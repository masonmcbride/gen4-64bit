/* Vulkan clip-triangle rasterizer.
 * Uses the installed Vulkan loader and driver. No software/fake-device
 * fallback. This is the clip-triangle helper, not the complete DS G3 renderer.
 * SPDX-License-Identifier: MIT */
#include "device.h"
#include "../graphics_memory.h"
#include "raster_spirv.h"
#include <cstdio>
#include <cstring>

struct HG_Raster : HGVulkanRenderer, RasterExtent {};
#define TRY(call) do { if (!HG_VulkanResult((call), #call)) return false; } while (0)

static bool buffer(HG_Raster *r, VkDeviceSize size, VkBufferUsageFlags usage,
                   VkBuffer &storage, VkDeviceMemory &memory) {
  return r->allocateBuffer(size, usage, r->hostMemory, 0, storage, memory);
}

static bool initialize(HG_Raster *r) {
  if (!r->open(VK_QUEUE_GRAPHICS_BIT, r->width, r->height))
    return false;
  VkImageCreateInfo image{VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO};
  image.imageType = VK_IMAGE_TYPE_2D;
  image.format = VK_FORMAT_R8G8B8A8_UNORM;
  image.extent = {r->width, r->height, 1};
  image.mipLevels = 1;
  image.arrayLayers = 1;
  image.samples = VK_SAMPLE_COUNT_1_BIT;
  image.tiling = VK_IMAGE_TILING_OPTIMAL;
  image.usage =
      VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT;
  image.sharingMode = VK_SHARING_MODE_EXCLUSIVE;
  TRY(r->CreateImage(r->device, &image, nullptr, &r->image));
  VkMemoryRequirements req;
  r->GetImageMemoryRequirements(r->device, r->image, &req);
  VkMemoryAllocateInfo allocation{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
  allocation.allocationSize = req.size;
  if (!r->memoryType(req.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT,
                  allocation.memoryTypeIndex))
    return false;
  TRY(r->AllocateMemory(r->device, &allocation, nullptr, &r->imageMemory));
  TRY(r->BindImageMemory(r->device, r->image, r->imageMemory, 0));
  VkImageViewCreateInfo view{VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO};
  view.image = r->image;
  view.viewType = VK_IMAGE_VIEW_TYPE_2D;
  view.format = image.format;
  view.subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1};
  TRY(r->CreateImageView(r->device, &view, nullptr, &r->view));
  VkAttachmentDescription attachment{};
  attachment.format = image.format;
  attachment.samples = VK_SAMPLE_COUNT_1_BIT;
  attachment.loadOp = VK_ATTACHMENT_LOAD_OP_CLEAR;
  attachment.storeOp = VK_ATTACHMENT_STORE_OP_STORE;
  attachment.stencilLoadOp = VK_ATTACHMENT_LOAD_OP_DONT_CARE;
  attachment.stencilStoreOp = VK_ATTACHMENT_STORE_OP_DONT_CARE;
  attachment.initialLayout = VK_IMAGE_LAYOUT_UNDEFINED;
  attachment.finalLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
  VkAttachmentReference color{0, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL};
  VkSubpassDescription subpass{};
  subpass.pipelineBindPoint = VK_PIPELINE_BIND_POINT_GRAPHICS;
  subpass.colorAttachmentCount = 1;
  subpass.pColorAttachments = &color;
  VkSubpassDependency dependencies[2]{};
  dependencies[0].srcSubpass = VK_SUBPASS_EXTERNAL;
  dependencies[0].dstSubpass = 0;
  dependencies[0].srcStageMask = VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT;
  dependencies[0].dstStageMask = VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT;
  dependencies[0].dstAccessMask = VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT;
  dependencies[1].srcSubpass = 0;
  dependencies[1].dstSubpass = VK_SUBPASS_EXTERNAL;
  dependencies[1].srcStageMask = VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT;
  dependencies[1].dstStageMask = VK_PIPELINE_STAGE_TRANSFER_BIT;
  dependencies[1].srcAccessMask = VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT;
  dependencies[1].dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
  VkRenderPassCreateInfo pass{VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO};
  pass.attachmentCount = 1;
  pass.pAttachments = &attachment;
  pass.subpassCount = 1;
  pass.pSubpasses = &subpass;
  pass.dependencyCount = 2;
  pass.pDependencies = dependencies;
  VkVertexInputBindingDescription binding{0, sizeof(HG_ClipVertex),
                                          VK_VERTEX_INPUT_RATE_VERTEX};
  VkVertexInputAttributeDescription attributes[2] = {
      {0, 0, VK_FORMAT_R32G32B32A32_SFLOAT, 0},
      {1, 0, VK_FORMAT_R32G32B32A32_SFLOAT, 16}};
  VkPipelineVertexInputStateCreateInfo input{
      VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO};
  input.vertexBindingDescriptionCount = 1;
  input.pVertexBindingDescriptions = &binding;
  input.vertexAttributeDescriptionCount = 2;
  input.pVertexAttributeDescriptions = attributes;
  if (!r->createGraphics(raster_vert, raster_frag, {r->width, r->height}, pass, input, false))
    return false;
  if (!buffer(r, VkDeviceSize(r->width) * r->height * 4,
              VK_BUFFER_USAGE_TRANSFER_DST_BIT, r->staging, r->stagingMemory))
    return false;
  void *pixels = nullptr;
  TRY(r->MapMemory(r->device, r->stagingMemory, 0, VK_WHOLE_SIZE, 0, &pixels));
  r->mapped = static_cast<uint8_t *>(pixels);
  return true;
}
extern "C" void HG_RasterDestroy(HG_Raster *r) {
  delete r;
}
extern "C" HG_Raster *HG_RasterCreate(uint32_t w, uint32_t h) {
  return RasterExtent::create(w, h, initialize);
}
static bool draw(HG_Raster *r, VkBuffer vertices, size_t count) {
  if (!r->beginCommands())
    return false;
  VkClearValue clear{};
  clear.color.float32[3] = 1;
  VkRenderPassBeginInfo pass{VK_STRUCTURE_TYPE_RENDER_PASS_BEGIN_INFO};
  pass.renderPass = r->renderPass;
  pass.framebuffer = r->framebuffer;
  pass.renderArea.extent = {r->width, r->height};
  pass.clearValueCount = 1;
  pass.pClearValues = &clear;
  r->CmdBeginRenderPass(r->command, &pass, VK_SUBPASS_CONTENTS_INLINE);
  r->CmdBindPipeline(r->command, VK_PIPELINE_BIND_POINT_GRAPHICS, r->graphics);
  if (count) {
    VkDeviceSize offset = 0;
    r->CmdBindVertexBuffers(r->command, 0, 1, &vertices, &offset);
    r->CmdDraw(r->command, uint32_t(count), 1, 0, 0);
  }
  r->CmdEndRenderPass(r->command);
  VkBufferImageCopy copy{};
  copy.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1};
  copy.imageExtent = {r->width, r->height, 1};
  r->CmdCopyImageToBuffer(r->command, r->image,
                          VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, r->staging, 1,
                          &copy);
  VkBufferMemoryBarrier barrier{VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER};
  barrier.srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
  barrier.dstAccessMask = VK_ACCESS_HOST_READ_BIT;
  barrier.srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
  barrier.dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
  barrier.buffer = r->staging;
  barrier.size = VK_WHOLE_SIZE;
  r->CmdPipelineBarrier(r->command, VK_PIPELINE_STAGE_TRANSFER_BIT,
                        VK_PIPELINE_STAGE_HOST_BIT, 0, 0, nullptr, 1, &barrier,
                        0, nullptr);
  return r->submitCommands();
}

extern "C" int HG_RasterDrawClipTriangles(HG_Raster *r,
                                          const HG_ClipVertex *v,
                                          size_t count, uint8_t *rgba,
                                          size_t stride) {
  if (!r || !r->accepts(v, count, rgba, stride))
    return 0;
  VkBuffer vertices{};
  VkDeviceMemory memory{};
  void *mapping = nullptr;
  bool ok = true;
  if (count) {
    ok = buffer(r, count * sizeof(*v), VK_BUFFER_USAGE_VERTEX_BUFFER_BIT,
                vertices, memory);
    if (ok)
      ok =
          HG_VulkanResult(r->MapMemory(r->device, memory, 0, VK_WHOLE_SIZE, 0, &mapping),
                 "vertex map");
    if (ok) {
      std::memcpy(mapping, v, count * sizeof(*v));
      r->UnmapMemory(r->device, memory);
    }
  }
  if (ok)
    ok = draw(r, vertices, count);
  if (ok)
    for (uint32_t y = 0; y < r->height; ++y)
      std::memcpy(rgba + size_t(y) * stride,
                  r->mapped + size_t(y) * r->width * 4,
                  size_t(r->width) * 4);
  if (vertices)
    r->DestroyBuffer(r->device, vertices, nullptr);
  if (memory)
    r->FreeMemory(r->device, memory, nullptr);
  return ok;
}
