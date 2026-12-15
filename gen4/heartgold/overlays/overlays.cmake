# Both object formats use the numeric overlay IDs from main.lsf. Mach-O
# selects fully supported images, PE also builds the incomplete archives.
if(WIN32)
    add_custom_target(heartgold_arm9 DEPENDS heartgold_main)
    set(native_images)
else()
    target_sources(heartgold_main PRIVATE ${hg_main_data_sources})
    find_program(HG_NATIVE_OTOOL NAMES otool REQUIRED)
    include("${gen4_overlay_dir}/selection.cmake")
    set(overlay_archives)
    set(hg_native_image_targets)
endif()

foreach(id IN LISTS hg_selected_overlay_ids)
    set(target ${hg_overlay_${id}_target})
    set(sources ${hg_overlay_${id}_sources})
    if(WIN32)
        set(data ${hg_overlay_${id}_data})
        if(hg_overlay_${id}_name STREQUAL "ds_protect")
            list(APPEND sources "${PROJECT_SOURCE_DIR}/os/dsprot_main_encrypted.c")
        endif()
        if(NOT sources AND NOT data)
            continue()
        endif()
        if(data)
            add_library(${target}_data OBJECT EXCLUDE_FROM_ALL ${data})
            list(APPEND sources $<TARGET_OBJECTS:${target}_data>)
        endif()
    endif()
    add_library(${target} STATIC ${sources})
    hg_compile_member(${target} heartgold_overlay_native_sources ${heartgold_compile_asset_targets})
    if(WIN32)
        set_target_properties(${target} PROPERTIES EXCLUDE_FROM_ALL TRUE)
        target_compile_options(${target} PRIVATE "-include${gen4_common}/overlays/windows/overlay_sections.h")
    endif()
    if(id EQUAL 45)
        hg_lobby_abi(${target})
    endif()
    if(WIN32)
        if(id EQUAL 45)
            target_sources(${target} PRIVATE "${PROJECT_SOURCE_DIR}/overlays/OVY_45/lobby_abi.cpp")
        endif()
        add_dependencies(heartgold_arm9 ${target})
        # OVY_0 uses only the reviewed Wi-Fi subset. OVY_13 remains an
        # unregistered source archive until its settings image is complete.
        if(id EQUAL 0)
            list(APPEND native_images "0=heartgold_windows_wifi")
        elseif(NOT id EQUAL 13)
            list(APPEND native_images "${id}=${target}")
        endif()
    else()
        if(id EQUAL 60)
            target_link_libraries(${target} PRIVATE nitro_sdk)
        endif()
        list(APPEND overlay_archives ${target})
        set(image heartgold_image_${id})
        gen4_overlay_image(${image} "${id}" ARCHIVE "${target}")
        list(APPEND hg_native_image_targets ${image})
    endif()
endforeach()

target_sources(heartgold_main PRIVATE "${game_source}/${dwc_root}/dwc_auth_wifi_id.c")
if(WIN32)
    set(wm_target heartgold_windows_wm)
    set(hg_dwc_control_storage "${native_root}/wifi/dwc_storage.c")
    target_sources(heartgold_main PRIVATE wireless/local_plaza_join.cpp os/wifi_setup_dispatch.c
        "${game_source}/tools/nitrogfx/cJSON.c")
else()
    set(wm_target heartgold_wm)
    set(hg_dwc_control_storage "${gen4_overlay_dir}/dwc_control_state.c")
endif()
gen4_dwc_nvram(heartgold_main)
gen4_dwc_storage("${game_source}" control "${hg_dwc_control_storage}")
add_library(${wm_target} STATIC)
gen4_wireless(${wm_target})
hg_compile_member(${wm_target} heartgold_overlay_native_sources)

if(WIN32)
    add_library(heartgold_windows_wifi STATIC wireless/native_access.c "${hg_dwc_control_storage}")
    hg_compile_member(heartgold_windows_wifi)
    target_compile_options(heartgold_windows_wifi PRIVATE
        "$<$<COMPILE_LANGUAGE:C,CXX>:-include${gen4_common}/overlays/windows/overlay_sections.h>")
    set(wifi_sources ${hg_dwc_sources})
    list(APPEND wifi_sources src/wifi_connection.c src/voice_chat.c src/voice_chat_conference.c)
    foreach(relative IN LISTS wifi_sources)
        hg_generate_member("${relative}" "${native_root}/wifi")
        target_sources(heartgold_windows_wifi PRIVATE "${native_root}/wifi/${relative}")
    endforeach()

    set(data_dir "${native_root}/dwc-data")
    hg_dwc_storage("${data_dir}" heartgold_windows_dwc_abi)
    add_library(heartgold_windows_wifi_data OBJECT ${dwc_selected})
    target_sources(heartgold_windows_wifi PRIVATE $<TARGET_OBJECTS:heartgold_windows_wifi_data>)
    add_library(heartgold_windows_wifi_resident_data OBJECT "${data_dir}/main.S")
    target_sources(heartgold_windows_runtime PRIVATE $<TARGET_OBJECTS:heartgold_windows_wifi_resident_data>)
    set_property(SOURCE "${PROJECT_SOURCE_DIR}/wireless/local_plaza_join.cpp"
        APPEND PROPERTY COMPILE_OPTIONS "-iquote${game_source}/tools/nitrogfx")
    target_compile_features(heartgold_main PRIVATE cxx_std_17)
    target_compile_definitions(heartgold_main PRIVATE HG_WIFI_SETUP_DLL=L"${GEN4_GAME}-ov13.dll")

    # These original modules have one DS SINIT each.
    set(hg_initializers "${graph_dir}/overlay-initializers.json")
    file(GENERATE OUTPUT "${hg_initializers}" CONTENT "{\"12\": 1, \"57\": 1}\n")
    gen4_link_windows_overlays(${GEN4_GAME} RESIDENT heartgold_main heartgold_windows_wm heartgold_windows_runtime ${sdk_resident}
        IMAGES ${native_images} UNREGISTERED 0 INITIALIZERS "${hg_initializers}")
    return()
endif()

# OVY_0 retains its logical ownership while sharing resident data with the main image.
if("0" IN_LIST hg_selected_overlay_ids)
    message(FATAL_ERROR "The Wi-Fi and DWC subsets conflict with complete OVY_0 ownership")
endif()
list(TRANSFORM hg_dwc_sources PREPEND "${native_root}/" OUTPUT_VARIABLE dwc_native)
add_library(hg_dwc_main STATIC ${dwc_native} "${hg_dwc_control_storage}")
target_sources(hg_dwc_main PRIVATE "${native_root}/src/voice_chat_conference.c")
hg_compile_member(hg_dwc_main heartgold_overlay_native_sources)
# Resident machine code retains its original OVY_0 provider identity. This
# archive has the native ABI already used by the existing Wi-Fi consumer;
# guest32-account/provider.a remains a separate representation.

target_link_libraries(heartgold PRIVATE hg_dwc_main)
target_sources(hg_dwc_main PRIVATE "${PROJECT_SOURCE_DIR}/wireless/native_access.c")
target_include_directories(hg_dwc_main PRIVATE "${PROJECT_SOURCE_DIR}/wireless")
# Derive system exports from the actual references in the Wi-Fi and voice code.
add_library(hg_dwc_services OBJECT
    "${native_root}/src/wifi_connection.c" "${native_root}/src/voice_chat.c")
hg_compile_member(hg_dwc_services heartgold_overlay_native_sources)
set_target_properties(hg_dwc_services PROPERTIES POSITION_INDEPENDENT_CODE ON)
target_sources(hg_dwc_main PRIVATE $<TARGET_OBJECTS:hg_dwc_services>)
target_link_libraries(heartgold PRIVATE heartgold_wm)

get_target_property(overlay_sdk_targets nitro_sdk INTERFACE_LINK_LIBRARIES)
set(overlay_main_targets heartgold_main heartgold_runtime heartgold_sound_storage native_host hg_dwc_main ${overlay_sdk_targets})
list(APPEND overlay_main_targets heartgold_wm)
if(TARGET heartgold_guest32_account)
    list(APPEND overlay_main_targets heartgold_guest32_account heartgold_guest32_crc heartgold_guest32_std heartgold_guest32_runtime heartgold_guest32_mi)
endif()
set(overlay_link_args)
set(overlay_link_dependencies)
if(TARGET heartgold_guest32_account)
    foreach(name account crc std)
        set(manifest "${PROJECT_BINARY_DIR}/guest32-${name}/providers.json")
        list(APPEND overlay_link_args --provider-manifest "${manifest}")
        list(APPEND overlay_link_dependencies "${manifest}")
    endforeach()
    list(APPEND overlay_link_args --provider-manifest "${guest_mi_manifest}")
    list(APPEND overlay_link_dependencies "${guest_mi_manifest}" heartgold_guest32_mi_manifest)
endif()
# Retain the original public ABI, including services only used by external callers.
foreach(symbol IN ITEMS WM_GetLinkLevel gWmWork DWC_GetMyAID DWC_ProcessFriendsMatch
    WifiConnection_GetTargetFriendIndex WifiConnection_ClassifyErrorCode
    WifiConnection_GetNumConnectionHost WifiConnection_SetClientCallback
    WifiConnection_StartAnybodyMatchmaking WifiConnection_StartVoiceChat WifiConnection_StopVoiceChat
    WifiConnection_SetDisconnectCallback VoiceChat_Init VoiceChat_SetEndCallback VoiceChat_Shutdown
    WifiConnection_ClearFriendDataChanged WifiConnection_GetFriendStatus WifiConnection_GetNewClientIndex
    WifiConnection_GetVoiceActivity WifiConnection_IsFriendDataChanged WifiConnection_IsVoiceChatEnabled
    WifiConnection_ResetStopServerMatching WifiConnection_SetConnectFilterCallback
    WifiConnection_SetDisconnectWhenAlone WifiConnection_SetExtraHeapEnabled
    WifiConnection_SetFriendStatusBuffer WifiConnection_SetOwnStatusData
    WifiConnection_SetVoiceChatEnabled WifiConnection_StopServerMatching WifiConnection_CheckError
    WifiConnection_Disconnect WifiConnection_FinishDisconnect WifiConnection_GetAid WifiConnection_Init
    WifiConnection_SendFromHost WifiConnection_SendToAll WifiConnection_SendToHost
    WifiConnection_SetErrorCallback WifiConnection_SetReceiveCallbacks WifiConnection_SetVoiceUnmuted
    WifiConnection_Shutdown WifiConnection_StartMatchmaking WifiConnection_Update
    WifiConnection_UpdateLogin gVoiceChat gDwcNetError gDwcNetAllocator gDwcNetConnection)
    list(APPEND overlay_link_args --resident-root "_${symbol}")
endforeach()
gen4_overlay_contract(heartgold heartgold_overlay_link_contract
    MAIN ${overlay_main_targets} IMAGES ${hg_native_image_targets}
    INITIALIZERS "${gen4_overlay_dir}/initializers.json"
    ARGS --image-graph "${PROJECT_BINARY_DIR}/native-graph/images.json"
        ${overlay_link_args}
        --resident-owner "$<TARGET_FILE:hg_dwc_main>=OVY_0"
        --resident-owner "$<TARGET_FILE:heartgold_wm>=main"
        "--resident-consumer;$<JOIN:$<TARGET_OBJECTS:hg_dwc_services>,;--resident-consumer;>"
    DEPENDS ${overlay_link_dependencies} hg_dwc_services $<TARGET_OBJECTS:hg_dwc_services>
        "${PROJECT_BINARY_DIR}/native-graph/images.json")

# Consolidated original-provider admission attempt. Its outputs remain staged
# until caller ABI, storage and lifecycle obligations are all established.
# Never link these guest entries under the native partial-provider identities.
if(TARGET heartgold_guest32_provider_closure)
    add_custom_target(heartgold_guest32_network_admission
        COMMAND "${Python3_EXECUTABLE}" -B "${hg_compiler_dir}/guest32/admission.py" --task guest32_admission
            --build "${PROJECT_BINARY_DIR}" --closure "${guest32_provider_dir}"
            --out "${gen4_overlay_dir}/guest32-admission"
            --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>
        BYPRODUCTS "${gen4_overlay_dir}/guest32-admission/admission.json"
            "${gen4_overlay_dir}/guest32-admission/libheartgold_image_0.dylib"
            "${gen4_overlay_dir}/guest32-admission/libheartgold_image_38.dylib"
        DEPENDS heartgold_guest32_provider_closure heartgold
            "${hg_compiler_dir}/guest32/admission.py"
        VERBATIM)
endif()

# Each of battle_main and ball_capsule_editor has one NitroStaticInit_.
set(hg_initializers "{}")
foreach(id IN LISTS hg_selected_overlay_ids)
    set(image heartgold_image_${id})
    set(count 0)
    if(id EQUAL 12 OR id EQUAL 57)
        set(count 1)
    endif()
    string(JSON hg_initializers SET "${hg_initializers}" "${id}" "${count}")
    if(id EQUAL 45)
        set_target_properties(${image} PROPERTIES LINKER_LANGUAGE CXX)
        target_sources(${image} PRIVATE
            "${PROJECT_SOURCE_DIR}/overlays/OVY_45/lobby_abi.cpp")
    endif()

    # GTS and WFC require the provider image before the wireless libraries.
    if(id EQUAL 75)
        target_link_libraries(${image} PRIVATE heartgold_image_70)
    elseif(id EQUAL 72)
        target_link_libraries(${image} PRIVATE heartgold_image_38)
    elseif(id EQUAL 73)
        target_link_libraries(${image} PRIVATE heartgold_image_72)
    endif()
    target_link_libraries(heartgold PRIVATE ${image})
endforeach()
file(GENERATE OUTPUT "${gen4_overlay_dir}/initializers.json" CONTENT "${hg_initializers}")
gen4_link_macos(heartgold "${game_source}/main.lsf"
    "${image_graph}" heartgold_cartridge)

# HG_NATIVE_WFC_ENTRY_DISPATCH
# Preserve original OVY_13 function ownership: the main image dispatches
# through dyld instead of requiring an unavailable permanent main definition.
set_property(SOURCE "${game_source}/src/network_overlay_loader.c" "${game_source}/src/wifi_club/wifi_club.c"
    APPEND PROPERTY COMPILE_DEFINITIONS "RunWifiSetupApp=HG_DispatchWifiSetupApp")
target_sources(heartgold PRIVATE
    "${PROJECT_SOURCE_DIR}/os/wifi_setup_dispatch.c")

add_custom_target(heartgold_native_images DEPENDS ${hg_native_image_targets} heartgold_overlay_bindings)
# Validate every original data member independently against its compiled ABI.
# The full OVY_0 has unresolved pointer-width and duplicate-provider constraints.
# Only its reviewed subsets are linked into the resident provider.
hg_dwc_storage("${PROJECT_BINARY_DIR}/dwc-native" heartgold_dwc_data_abi)

# OVY_39 private runtime views are checked against their actual source, not
# duplicated host declarations. Link only the real data member and SDK services.
add_custom_target(heartgold_global_terminal_data DEPENDS
    "${gen4_overlay_dir}/data/asm/global_terminal_data.S"
    "${gen4_overlay_dir}/data/asm/global_terminal_socket_data.S")
add_dependencies(heartgold_overlay_39 heartgold_global_terminal_data)

target_include_directories(heartgold PRIVATE
    "${PROJECT_SOURCE_DIR}"
    "${PROJECT_SOURCE_DIR}/os")

# Original producer + texture-matrix closure; no gecom transport or renderer.
set(g3_probe_tables "${PROJECT_BINARY_DIR}/g3-probe/nnsys_tables.c")
gen4_source_job(sdk "" g3-probe-tables "${game_source}/lib/asm/nnsys_data.s" "${g3_probe_tables}")
add_custom_target(heartgold_g3_probe_tables DEPENDS "${g3_probe_tables}")

if(TARGET heartgold_runtime)
    # Reuse one deterministic native output for this original assembly input.
    # Its original main-owned callback globals also serve native overlay imports.
    add_dependencies(heartgold_runtime heartgold_g3_probe_tables)
    target_sources(heartgold_runtime PRIVATE "${g3_probe_tables}")
    target_compile_definitions(heartgold_runtime PRIVATE HG_NATIVE_NNSYS_DATA)
    target_include_directories(heartgold_runtime PRIVATE "${PROJECT_BINARY_DIR}/native/lib/include")
    target_compile_options(heartgold_runtime PRIVATE "-idirafter${game_source}/lib/include")
endif()

# Whole-production native IR constraints. Guest32 keeps its original DS layout.
set(hg_slot_dir "${PROJECT_BINARY_DIR}/semantic-slots")
set(hg_slot_driver "${PROJECT_SOURCE_DIR}/compiler/guest32/closure.py")
set(hg_slot_targets heartgold_main hg_dwc_services hg_dwc_main ${overlay_archives})
list(REMOVE_DUPLICATES hg_slot_targets)
set(hg_slot_outputs)
set(hg_slot_members)
set(hg_slot_sources)
set(hg_slot_approvals)
foreach(target IN LISTS hg_slot_targets)
    get_target_property(sources ${target} SOURCES)
    foreach(source IN LISTS sources)
        if(source MATCHES "\\.(c|cpp|cc)$")
            get_filename_component(source_abs "${source}" ABSOLUTE BASE_DIR "${PROJECT_SOURCE_DIR}")
            list(APPEND hg_slot_sources "${source_abs}")
            string(SHA256 member "${target}|${source_abs}")
            list(APPEND hg_slot_approvals "${hg_slot_dir}/members/${member}/codegen.json")
            list(APPEND hg_slot_members "${hg_slot_dir}/members/${member}")
        endif()
    endforeach()
endforeach()
# promoted.ll is conditional on the analysis selecting a transformation. Its
# consumers track it through their per-object approvals and compiler depfiles.
# Declaring it for unchanged modules makes every subsequent Ninja run dirty.
foreach(file original.bc original.d original.bc.receipt.json frontend.log frontend-time-trace.json)
    set(paths ${hg_slot_members})
    list(TRANSFORM paths APPEND "/${file}")
    list(APPEND hg_slot_outputs ${paths})
endforeach()
list(REMOVE_DUPLICATES hg_slot_approvals)
list(REMOVE_DUPLICATES hg_slot_sources)
add_custom_command(OUTPUT "${hg_slot_dir}/complete.stamp"
    BYPRODUCTS "${hg_slot_dir}/plan.json" "${hg_slot_dir}/registry.json"
        "${hg_slot_dir}/profile.json"
        "${hg_slot_dir}/frontend-batch-profile.json"
        "${hg_slot_dir}/analysis-receipt.json"
        "${hg_slot_dir}/plan.pending.json.profile.json"
        "${hg_slot_dir}/inputs.json" "${hg_slot_dir}/plan.pending.json"
        "${hg_slot_dir}/census.lock" ${hg_slot_outputs}
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_slot_driver}" --task semantic_slots
        --build "${PROJECT_BINARY_DIR}" --lowerer $<TARGET_FILE:guest32-lower>
    DEPENDS guest32-lower guest32-codegen native-object-launcher "${hg_slot_driver}" "${PROJECT_BINARY_DIR}/compile_commands.json"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py" ${gen4_source_tools} "${gen4_guest_link}"
        "${PROJECT_BINARY_DIR}/guest32-compiler/codegen-inputs.json"
        ${hg_slot_sources}
        "${PROJECT_SOURCE_DIR}/compiler/guest32/catalogue.json"
        "${hg_compiler_dir}/data/catalogue.json"
        "${hg_compiler_dir}/native_data_ir.py" "${gen4_assembly_script}"
        heartgold_native_headers heartgold_overlay_native_sources
        fx_constants ${heartgold_compile_asset_targets}
    DEPFILE "${hg_slot_dir}/census.d"
    VERBATIM)
add_custom_target(heartgold_semantic_slots DEPENDS "${hg_slot_dir}/complete.stamp")
# One bulk metadata check replaces a separate Make rule for every unit. It
# repairs missing records before objects are visited and preserves valid mtimes.
add_custom_target(heartgold_semantic_slot_approvals
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_slot_driver}" --task semantic_slots ensure "${hg_slot_dir}/registry.json"
    BYPRODUCTS ${hg_slot_approvals}
    DEPENDS heartgold_semantic_slots VERBATIM)
foreach(target IN LISTS hg_slot_targets)
    add_dependencies(${target} heartgold_semantic_slot_approvals)
    set(launcher "${Python3_EXECUTABLE};-B;${gen4_compilation};--approved-object;${hg_slot_dir}/registry.json")
    set_target_properties(${target} PROPERTIES C_COMPILER_LAUNCHER "${launcher}" CXX_COMPILER_LAUNCHER "${launcher}")
endforeach()
