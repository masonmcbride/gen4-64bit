/* GPU implementation of the reference metal_raster.mm boundary.
 * Uses the installed Vulkan loader and driver. No software/fake-device
 * fallback. This is the clip-triangle helper, not the complete DS G3 renderer.
 * SPDX-License-Identifier: MIT */
#include "device.h"
#include "raster.h"
#include "raster_spirv.h"
#include <cstdio>
#include <cstring>
#include <limits>
#include <new>

#define VK_DEVICE_FUNCTIONS(X)                                                 \
  X(GetDeviceQueue) X(CreateImage) X(DestroyImage)                             \
      X(GetImageMemoryRequirements) X(AllocateMemory) X(FreeMemory) X(         \
          BindImageMemory) X(CreateImageView) X(DestroyImageView)              \
          X(CreateRenderPass) X(DestroyRenderPass) X(CreateFramebuffer) X(     \
              DestroyFramebuffer) X(CreateShaderModule) X(DestroyShaderModule) \
              X(CreatePipelineLayout) X(DestroyPipelineLayout) X(              \
                  CreateGraphicsPipelines) X(DestroyPipeline) X(CreateBuffer)  \
                  X(DestroyBuffer) X(GetBufferMemoryRequirements)              \
                      X(BindBufferMemory) X(MapMemory) X(UnmapMemory)          \
                          X(CreateCommandPool) X(DestroyCommandPool)           \
                              X(AllocateCommandBuffers) X(ResetCommandPool) X( \
                                  BeginCommandBuffer) X(EndCommandBuffer)      \
                                  X(CmdBeginRenderPass) X(CmdEndRenderPass) X( \
                                      CmdBindPipeline) X(CmdBindVertexBuffers) \
                                      X(CmdDraw) X(CmdCopyImageToBuffer)       \
                                          X(CmdPipelineBarrier) X(QueueSubmit) \
                                              X(CreateFence) X(DestroyFence)   \
                                                  X(WaitForFences)             \
                                                      X(ResetFences)           \
                                                          X(DeviceWaitIdle)
struct HGVulkanRaster : HGVulkanDevice {
#define MEMBER(N) PFN_vk##N N{};
  VK_DEVICE_FUNCTIONS(MEMBER)
#undef MEMBER
  VkQueue queue{};
  VkImage image{};
  VkDeviceMemory imageMemory{}, stagingMemory{};
  VkImageView view{};
  VkRenderPass pass{};
  VkFramebuffer framebuffer{};
  VkPipelineLayout layout{};
  VkPipeline pipeline{};
  VkBuffer staging{};
  void *pixels{};
  VkCommandPool pool{};
  VkCommandBuffer command{};
  VkFence fence{};
  uint32_t width{}, height{};
};
#define TRY(C)                                                                 \
  do {                                                                         \
    if (!HG_VulkanResult((C), #C))                                                      \
      return false;                                                            \
  } while (0)
static bool buffer(HGVulkanRaster *r, VkDeviceSize size,
                   VkBufferUsageFlags usage, VkBuffer &b,
                   VkDeviceMemory &memory) {
  VkBufferCreateInfo ci{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};
  ci.size = size;
  ci.usage = usage;
  ci.sharingMode = VK_SHARING_MODE_EXCLUSIVE;
  TRY(r->CreateBuffer(r->device, &ci, nullptr, &b));
  VkMemoryRequirements req;
  r->GetBufferMemoryRequirements(r->device, b, &req);
  VkMemoryAllocateInfo alloc{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
  alloc.allocationSize = req.size;
  if (!r->memoryType(req.memoryTypeBits,
                  VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT |
                      VK_MEMORY_PROPERTY_HOST_COHERENT_BIT,
                  alloc.memoryTypeIndex))
    return false;
  TRY(r->AllocateMemory(r->device, &alloc, nullptr, &memory));
  TRY(r->BindBufferMemory(r->device, b, memory, 0));
  return true;
}
static bool initialize(HGVulkanRaster *r) {
  if (!r->open(VK_QUEUE_GRAPHICS_BIT, r->width, r->height))
    return false;
#define LOAD(N)                                                                \
  r->N =                                                                       \
      reinterpret_cast<PFN_vk##N>(r->GetDeviceProcAddr(r->device, "vk" #N));   \
  if (!r->N)                                                                   \
    return false;
  VK_DEVICE_FUNCTIONS(LOAD)
#undef LOAD
  r->GetDeviceQueue(r->device, r->family, 0, &r->queue);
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
  TRY(r->CreateRenderPass(r->device, &pass, nullptr, &r->pass));
  VkFramebufferCreateInfo fb{VK_STRUCTURE_TYPE_FRAMEBUFFER_CREATE_INFO};
  fb.renderPass = r->pass;
  fb.attachmentCount = 1;
  fb.pAttachments = &r->view;
  fb.width = r->width;
  fb.height = r->height;
  fb.layers = 1;
  TRY(r->CreateFramebuffer(r->device, &fb, nullptr, &r->framebuffer));
  VkShaderModule modules[2]{};
  VkShaderModuleCreateInfo shader{VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO};
  shader.codeSize = sizeof(raster_vert);
  shader.pCode = raster_vert;
  TRY(r->CreateShaderModule(r->device, &shader, nullptr, &modules[0]));
  shader.codeSize = sizeof(raster_frag);
  shader.pCode = raster_frag;
  if (!HG_VulkanResult(r->CreateShaderModule(r->device, &shader, nullptr, &modules[1]),
              "fragment shader")) {
    r->DestroyShaderModule(r->device, modules[0], nullptr);
    return false;
  }
  VkPipelineShaderStageCreateInfo stages[2]{};
  for (int i = 0; i < 2; ++i) {
    stages[i].sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO;
    stages[i].stage =
        i ? VK_SHADER_STAGE_FRAGMENT_BIT : VK_SHADER_STAGE_VERTEX_BIT;
    stages[i].module = modules[i];
    stages[i].pName = "main";
  }
  VkVertexInputBindingDescription binding{0, sizeof(HGVulkanClipVertex),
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
  VkPipelineInputAssemblyStateCreateInfo assembly{
      VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO};
  assembly.topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST;
  VkViewport viewport{0, 0, float(r->width), float(r->height), 0, 1};
  VkRect2D scissor{{0, 0}, {r->width, r->height}};
  VkPipelineViewportStateCreateInfo vp{
      VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO};
  vp.viewportCount = 1;
  vp.pViewports = &viewport;
  vp.scissorCount = 1;
  vp.pScissors = &scissor;
  VkPipelineRasterizationStateCreateInfo raster{
      VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO};
  raster.polygonMode = VK_POLYGON_MODE_FILL;
  raster.cullMode = VK_CULL_MODE_NONE;
  raster.frontFace = VK_FRONT_FACE_COUNTER_CLOCKWISE;
  raster.lineWidth = 1;
  VkPipelineMultisampleStateCreateInfo samples{
      VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO};
  samples.rasterizationSamples = VK_SAMPLE_COUNT_1_BIT;
  VkPipelineColorBlendAttachmentState blend{};
  blend.colorWriteMask = 15;
  VkPipelineColorBlendStateCreateInfo blends{
      VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO};
  blends.attachmentCount = 1;
  blends.pAttachments = &blend;
  VkPipelineLayoutCreateInfo layout{
      VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO};
  VkResult rc =
      r->CreatePipelineLayout(r->device, &layout, nullptr, &r->layout);
  VkGraphicsPipelineCreateInfo pipeline{
      VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO};
  pipeline.stageCount = 2;
  pipeline.pStages = stages;
  pipeline.pVertexInputState = &input;
  pipeline.pInputAssemblyState = &assembly;
  pipeline.pViewportState = &vp;
  pipeline.pRasterizationState = &raster;
  pipeline.pMultisampleState = &samples;
  pipeline.pColorBlendState = &blends;
  pipeline.layout = r->layout;
  pipeline.renderPass = r->pass;
  if (rc == VK_SUCCESS)
    rc = r->CreateGraphicsPipelines(r->device, VK_NULL_HANDLE, 1, &pipeline,
                                    nullptr, &r->pipeline);
  for (auto module : modules)
    r->DestroyShaderModule(r->device, module, nullptr);
  TRY(rc);
  if (!buffer(r, VkDeviceSize(r->width) * r->height * 4,
              VK_BUFFER_USAGE_TRANSFER_DST_BIT, r->staging, r->stagingMemory))
    return false;
  TRY(r->MapMemory(r->device, r->stagingMemory, 0, VK_WHOLE_SIZE, 0,
                   &r->pixels));
  VkCommandPoolCreateInfo pool{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
  pool.queueFamilyIndex = r->family;
  TRY(r->CreateCommandPool(r->device, &pool, nullptr, &r->pool));
  VkCommandBufferAllocateInfo command{
      VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};
  command.commandPool = r->pool;
  command.level = VK_COMMAND_BUFFER_LEVEL_PRIMARY;
  command.commandBufferCount = 1;
  TRY(r->AllocateCommandBuffers(r->device, &command, &r->command));
  VkFenceCreateInfo fence{VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
  TRY(r->CreateFence(r->device, &fence, nullptr, &r->fence));
  return true;
}
extern "C" void HG_VulkanRasterDestroy(HGVulkanRaster *r) {
  if (!r)
    return;
  if (r->device && r->DeviceWaitIdle)
    r->DeviceWaitIdle(r->device);
  if (r->pixels)
    r->UnmapMemory(r->device, r->stagingMemory);
#define DESTROY(H, F)                                                          \
  if (r->H && r->F)                                                            \
  r->F(r->device, r->H, nullptr)
  DESTROY(fence, DestroyFence);
  DESTROY(pool, DestroyCommandPool);
  DESTROY(staging, DestroyBuffer);
  DESTROY(stagingMemory, FreeMemory);
  DESTROY(pipeline, DestroyPipeline);
  DESTROY(layout, DestroyPipelineLayout);
  DESTROY(framebuffer, DestroyFramebuffer);
  DESTROY(pass, DestroyRenderPass);
  DESTROY(view, DestroyImageView);
  DESTROY(image, DestroyImage);
  DESTROY(imageMemory, FreeMemory);
#undef DESTROY
  delete r;
}
extern "C" HGVulkanRaster *HG_VulkanRasterCreate(uint32_t w, uint32_t h) {
  if (!w || !h || size_t(w) > SIZE_MAX / 4 ||
      size_t(h) > SIZE_MAX / (size_t(w) * 4))
    return nullptr;
  auto r = new (std::nothrow) HGVulkanRaster{};
  if (!r)
    return nullptr;
  r->width = w;
  r->height = h;
  if (!initialize(r)) {
    HG_VulkanRasterDestroy(r);
    return nullptr;
  }
  return r;
}
static bool draw(HGVulkanRaster *r, VkBuffer vertices, size_t count) {
  TRY(r->ResetCommandPool(r->device, r->pool, 0));
  TRY(r->ResetFences(r->device, 1, &r->fence));
  VkCommandBufferBeginInfo begin{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
  begin.flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT;
  TRY(r->BeginCommandBuffer(r->command, &begin));
  VkClearValue clear{};
  clear.color.float32[3] = 1;
  VkRenderPassBeginInfo pass{VK_STRUCTURE_TYPE_RENDER_PASS_BEGIN_INFO};
  pass.renderPass = r->pass;
  pass.framebuffer = r->framebuffer;
  pass.renderArea.extent = {r->width, r->height};
  pass.clearValueCount = 1;
  pass.pClearValues = &clear;
  r->CmdBeginRenderPass(r->command, &pass, VK_SUBPASS_CONTENTS_INLINE);
  r->CmdBindPipeline(r->command, VK_PIPELINE_BIND_POINT_GRAPHICS, r->pipeline);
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
  TRY(r->EndCommandBuffer(r->command));
  VkSubmitInfo submit{VK_STRUCTURE_TYPE_SUBMIT_INFO};
  submit.commandBufferCount = 1;
  submit.pCommandBuffers = &r->command;
  TRY(r->QueueSubmit(r->queue, 1, &submit, r->fence));
  TRY(r->WaitForFences(r->device, 1, &r->fence, VK_TRUE, UINT64_MAX));
  return true;
}
extern "C" int HG_VulkanRasterDrawClipTriangles(HGVulkanRaster *r,
                                                const HGVulkanClipVertex *v,
                                                size_t count, uint8_t *rgba,
                                                size_t stride) {
  if (!r || !rgba || count % 3 || (count && !v) ||
      stride < size_t(r->width) * 4 || count > SIZE_MAX / sizeof(*v) ||
      count > UINT32_MAX || size_t(r->height) > SIZE_MAX / stride)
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
                  static_cast<uint8_t *>(r->pixels) + size_t(y) * r->width * 4,
                  size_t(r->width) * 4);
  if (vertices)
    r->DestroyBuffer(r->device, vertices, nullptr);
  if (memory)
    r->FreeMemory(r->device, memory, nullptr);
  return ok;
}
