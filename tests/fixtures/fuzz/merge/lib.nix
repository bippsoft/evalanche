# The pinned lib with a patched `lib/modules.nix`, for the merge rows of the
# fixture catalogue (#29). The catalogue test copies this directory into its
# working directory, writes the patched copy to `lib/modules.nix` and
# writes `pinned.nix`, which imports the real path of the pinned lib.
# `evalModules` and the `mk*` functions follow the patched copy, and the lib
# root is `lib/`, so frames in the target files stay target frames.
let
  pinned = import ./pinned.nix;
in
pinned.extend (self: super: { modules = import ./lib/modules.nix { lib = self; }; })
