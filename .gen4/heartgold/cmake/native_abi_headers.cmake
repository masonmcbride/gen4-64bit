# HG_POKEMON_VFS_ABI
# Preserve original include ordering and redirect serialized ABI headers.
set(hg_pokemon_vfs "${native_root}/pokemon-abi-vfs.json")

file(GENERATE OUTPUT "${hg_pokemon_vfs}" CONTENT
"{
  \"version\": 0,
  \"use-external-names\": false,
  \"roots\": [
    {
      \"type\": \"file\",
      \"name\": \"${game_source}/include/pokemon_types_def.h\",
      \"external-contents\": \"${native_root}/include/pokemon_types_def.h\"
    },
    {
      \"type\": \"file\",
      \"name\": \"${game_source}/include/mystery_gift.h\",
      \"external-contents\": \"${native_root}/include/mystery_gift.h\"
    }
  ]
}
")

