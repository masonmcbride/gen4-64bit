set(native_headers
    lib/include/nnsys/g3d/kernel.h
    include/field/map_prop_render.h
    include/frontier/frontier_script_commands.h
    include/map_object_movement.h include/field_union_chat_marker.h include/map_object_movement_commands_internal.h include/render_model.h include/script.h include/field_ground_dust.h include/encounter.h include/player_avatar_actions.h include/player_avatar_movement.h include/field_footprints.h include/render_animation.h include/field_warp_reset.h include/field_trainer_reveal.h include/field_warp_arrow.h include/field_rock_climb_effect.h include/field_shadow.h include/field_follow_mon_ball.h include/follow_mon.h include/field_tall_grass.h include/field_very_tall_grass.h include/field_unused_billboard_effect.h include/field_reflection.h include/map_object_movement_utilities.h include/field_puddle_splash.h include/field_apricorn_regrowth.h include/union_room_objects.h include/field_hidden_object_cover.h include/field_mud_splash.h include/field_emote_bubble.h include/field_shallow_water_ripple.h include/comm_player_manager_internal.h include/field_system.h include/field/map_object_render_internal.h include/field/apricorn_tree_anim.h include/field/map_object_billboard_motion.h include/field/field_effect_helpers.h include/field/fly_landing_effect.h include/field/map_object_model_list.h include/field/field_move_cut_in.h include/field/field_flash_darkness.h include/field/map_object_render.h include/field/spin_slide.h include/field/map_object_models.h include/field/field_effect_manager_internal.h include/field/field_shaymin_form_change.h include/field_time_events.h include/overlay_01.h include/field_misc_events.h include/spin_trade_flow.h include/npc_trade.h include/get_egg.h include/field_terrain.h include/colosseum_internal.h include/mailbox_app.h include/comm_player_manager.h include/launch_application.h include/wireless_trade_select_mon_internal.h include/union_chat_log.h include/pokeathlon_course_task.h include/script_manager.h include/gymmick_init.h include/bug_contest.h include/magnet_train_ride.h include/save_local_field_data.h include/overlay_02.h include/mart.h include/alph_checks.h include/field_transition_effects.h include/field_move.h include/field_warp_reset_suppress.h include/map_object_manager.h include/spawn_warp_lookup_internal.h include/blackout.h include/map_object_behavior.h include/communication_club_link.h include/field_system_rtc_weather.h include/frontier_field_system.h include/scrcmd.h include/headbutt_tree.h include/overlay_26.h include/money_box.h include/terrain_attributes.h include/map_object_movement_commands.h include/legendary_cinematic_task.h include/overlay_03.h include/field_bgm.h include/frontier_field_support.h include/union_room_talk.h include/union_room_internal.h include/apricorn_tree.h include/union_room.h include/spawn_warp.h include/map_object_movement_utilities_internal.h include/ship_voyage.h include/catching_show.h include/overlay_124.h include/location_backup.h include/overlay_25.h include/vs_recorder_app_internal.h include/gymmick_collision.h include/choose_starter.h include/overlay_04.h include/field_interaction.h include/gear_phone_ring_manager.h include/trainer_card_data.h include/communication_club_link_internal.h include/field_take_photo.h include/global_terminal/global_terminal_app.h include/record_mixing/record_mixing.h include/field/pal_pad_registration.h include/field/encounter_check.h include/field/script_menu.h include/field/door_transition.h include/field/touch_mart_app.h include/field/rock_smash_item.h include/field/warp_spin.h include/field/field_camera_zoom.h include/field/map_load_manager.h include/field/field_control.h include/field/field_camera.h include/field/field_move_effects.h include/field/touchscreen_choice_menu.h include/field/field_bottom_screen.h include/field/signpost.h include/field/field_follow_mon.h include/field/encounter_effect.h include/field/legend_cutscene_camera.h include/field/bottom_screen_app.h include/field/fieldmap.h include/frontier/frontier.h include/application/view_photo.h include/overlay_2/overlay_02_field_utils.h include/overlay_2/event_cutscene.h include/overlay_2/gear_phone_calls.h src/data/fieldmap/script_cmd_table.h include/naming_screen.h include/task.h include/launch_application_internal.h include/party_menu.h include/safari_decoration_task.h include/map_events.h include/frontier_launch.h include/safari_zone_encounters.h include/trade_communication_internal.h include/global_terminal/global_terminal_app_internal.h include/record_mixing/record_mixing_internal.h include/field/overlay116_scene_internal.h include/field/encounter_effect_leaders.h include/field/map_load_manager_internal.h include/frontier/battle_arcade_setup.h include/frontier/battle_tower_setup.h include/frontier/battle_factory_setup.h include/frontier/battle_castle_setup.h include/frontier/battle_hall_setup.h include/application/mailbox_app_internal.h include/application/pokegear/pokegear_internal.h include/battle_transition_task.h include/battle_greeting_task.h include/drawing_session.h include/party_context_menu.h include/oaks_speech.h include/mart_bag_task.h include/game_clear.h include/overlay_94.h include/map_preview_graphic.h include/hatch_egg_task.h include/party_menu_list_items.h include/wifi_club.h include/field_overworld_transition.h include/oaks_speech_internal.h include/party_menu_sprites.h include/field_transition_tasks.h include/touch_save_app.h include/hatch_egg_task_data.h include/alph_puzzle.h include/field_warp_tasks.h include/party_menu_items.h include/field_overworld_restore.h include/start_menu.h include/scrcmd_link_sync.h include/field_use_item.h include/gts/gts_internal.h include/field/weather_manager.h include/application/palpad/palpad_internal.h include/application/apricorn_box/apricorn_box_overlay_internal.h include/application/pokegear/radio/radio_internal.h include/application/pokegear/configure/pokegear_configure_internal.h include/application/pokegear/map/pokegear_map_internal.h include/application/pokegear/phone/phone_internal.h include/hatch_egg_app_internal.h include/bag_view.h include/application/apricorn_box/apricorn_box_screen_internal.h
    include/field_effects.h include/field/field_effect_manager.h include/player_avatar.h include/field_surf_mount.h include/field_emote_mark.h include/map_object_behavior_internal.h include/map_object_follow_internal.h include/map_object_follow.h include/map_object.h
    include/lobby_chat_request.h include/lobby_chat_internal.h
    include/lobby_vector.h
    include/lobby_tree.h include/lobby_chat_manager.h include/ppw_lobby_work.h
    include/overlay45_string_search.h
    include/lobby_sort.h
    include/berry_pots_app_internal.h include/nintendo_wfc_connect_unused.h
    include/wifi_plaza/wifi_plaza_internal.h
    include/wifi_setup/wifi_setup_ui.h
    lib/include/dwc/http_internal.h lib/include/dwc/chat_internal.h
    include/comm_state_internal.h include/orbit_cursor.h include/field/field_fog.h
    include/drawing_session_link_internal.h include/record_mixing/record_mixing_link_internal.h
    include/voice_chat.h lib/include/nitro/os/printf.h lib/include/vct/vct_audio_internal.h
    lib/include/nitro/wm/wm_internal.h lib/include/nitro/os/ownerInfo.h
    lib/include/nnsys/g3d_render_internal.h lib/include/nnsys/snd_internal.h
    lib/include/nnsys/snd/sndarc.h
    lib/include/nnsys/snd_arc_internal.h lib/include/nnsys/snd_arc_strm_internal.h
    lib/include/nnsys/g2d/g2d_CellTransferManager.h lib/NitroDWC/src/tree-iterator4.h)
list(APPEND native_headers
    include/pokemon_types_def.h
    include/mystery_gift.h
    include/battle/battle.h
    include/battle/trainer_ai.h
    include/battle/battle_pokepic_bob.h
    include/battle/battle_terrain.h
    include/battle/battle_022378C0.h
    lib/include/dwc/auth_internal.h
    lib/include/dwc/net_common_internal.h
    include/wifi_setup/wifi_setup_connection_screens.h
    include/application/pokewalker/pokewalker_ir.h
    include/application/pokewalker/pokewalker_ir_internal.h
    lib/include/nitro/card/card_spi_wait_internal.h)
if(WIN32)
    list(APPEND native_headers include/lobby_event_deque.h)
endif()
set(header_outputs)
foreach(relative IN LISTS native_headers)
    set(extra)
    if(relative STREQUAL "include/application/pokewalker/pokewalker_ir_internal.h")
        list(APPEND extra "${game_source}/src/application/pokewalker/pokewalker_ir_requests.c")
    endif()
    set(output "${native_root}/${relative}")
    set(kind native)
    if(relative IN_LIST windows_adaptations)
        set(kind windows-native)
    endif()
    native_generate(${kind} "${game_source}/${relative}" "${output}" ${extra})
    list(APPEND header_outputs "${output}")
endforeach()
add_custom_target(heartgold_native_headers DEPENDS ${header_outputs})

