# The known divergences between the pinned evaluators, decided in #21 and
# built in #46. `docs/divergences.md` has one section per id, and the
# `divergences` flake check runs every probe under both evaluators. The
# package build converts this file to JSON with `nix eval --json`, so a run
# never evaluates it.
#
# A side of `match` gives `class` and optionally `message`, a regex that
# must fullmatch the message with ANSI and OSC 8 codes removed and no
# literal replaced. An entry without `match` is probe-only and never matches
# a case. Entries are tried in file order and the first match wins.
[
  {
    id = "url-literals";
    description = "Lix rejects URL literals by default. CppNix accepts them.";
    source = "https://docs.lix.systems/manual/lix/stable/release-notes/rl-2.92.html";
    intentional = true;
    upstream = null;
    probe = ''{ a = http://example.com; }'';
    match = {
      cppnix = {
        class = "success";
      };
      lix = {
        class = "eval-error";
        message = ''URL literals are deprecated, .*'';
      };
    };
  }
  {
    id = "ancient-let";
    description = "Lix rejects the old `let { body = ...; }` syntax by default. CppNix accepts it.";
    source = "https://docs.lix.systems/manual/lix/stable/release-notes/rl-2.92.html";
    intentional = true;
    upstream = null;
    probe = ''let { body = 1; }'';
    match = {
      cppnix = {
        class = "success";
      };
      lix = {
        class = "eval-error";
        message = ''let \{ is deprecated .*ancient-let.*'';
      };
    };
  }
  {
    id = "rec-set-overrides";
    description = "Lix rejects `__overrides` in a recursive attrset by default. CppNix applies it.";
    source = "https://docs.lix.systems/manual/lix/stable/release-notes/rl-2.92.html";
    intentional = true;
    upstream = null;
    probe = ''rec { a = 1; __overrides = { a = 2; }; }'';
    match = {
      cppnix = {
        class = "success";
      };
      lix = {
        class = "eval-error";
        message = ''__overrides attributes are deprecated .*rec-set-overrides.*'';
      };
    };
  }
  {
    id = "fromjson-nul";
    description = "Lix accepts a NUL byte in a string from `builtins.fromJSON`. CppNix rejects it.";
    source = "https://docs.lix.systems/manual/lix/stable/release-notes/rl-2.94.html";
    intentional = true;
    upstream = null;
    probe = ''builtins.fromJSON "\"\\u0000\""'';
    match = {
      cppnix = {
        class = "eval-error";
        message = ''input string .* cannot be represented as Nix string because it contains null bytes'';
      };
      lix = {
        class = "success";
      };
    };
  }
  {
    id = "function-equality";
    description = "A function compared with itself is `true` on Lix and `false` on CppNix. Distinct lambdas compare `false` on both.";
    source = "https://docs.lix.systems/manual/lix/stable/release-notes/rl-2.94.html";
    intentional = true;
    upstream = null;
    probe = ''let f = x: x; in f == f'';
  }
  {
    id = "missing-builtins";
    description = "Lix lacks `builtins.convertHash`, which CppNix provides.";
    source = "https://nix.dev/manual/nix/2.36/language/builtins.html#builtins-convertHash";
    intentional = false;
    upstream = "https://git.lix.systems/lix-project/lix/issues/602";
    probe = ''builtins.convertHash { hash = "sha256-47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU="; toHashFormat = "base16"; }'';
    match = {
      cppnix = {
        class = "success";
      };
      lix = {
        class = "eval-error";
        message = ''attribute 'convertHash' missing'';
      };
    };
  }
  {
    id = "print-call-depth";
    description = "CppNix applies `max-call-depth` while forcing a deeply nested value, so a list nested 12000 deep fails there. Lix does not bound deep forcing.";
    source = "https://nix.dev/manual/nix/2.36/command-ref/conf-file.html#conf-max-call-depth";
    intentional = true;
    upstream = null;
    probe = ''let f = n: if n == 0 then [ ] else [ (f (n - 1)) ]; in f 12000'';
    match = {
      cppnix = {
        class = "stack-overflow";
        message = ''stack overflow; max-call-depth exceeded'';
      };
      lix = {
        class = "success";
      };
    };
  }
  {
    id = "float-to-int-range";
    description = "Lix 2.95 saturates `builtins.ceil` and `builtins.floor` results outside the Nix integer range. CppNix rejects them. Lix 2.96 rejects them too.";
    source = "https://docs.lix.systems/manual/lix/stable/release-notes/rl-2.96.html";
    intentional = false;
    upstream = null;
    probe = ''builtins.ceil 1.0e30'';
    match = {
      cppnix = {
        class = "eval-error";
        message = ''NixFloat argument .* is not in the range of NixInt'';
      };
      lix = {
        class = "success";
      };
    };
  }
  {
    id = "fromjson-int-range";
    description = "CppNix rejects JSON integers from 2^63 to 2^64 - 1. Lix returns them as floats.";
    source = "https://github.com/NixOS/nix/blob/2.36.0/src/libexpr/json-to-value.cc#L137";
    intentional = false;
    upstream = null;
    probe = ''builtins.fromJSON "9223372036854775808"'';
    match = {
      cppnix = {
        class = "eval-error";
        message = ''unsigned json number .* outside of Nix integer range'';
      };
      lix = {
        class = "success";
      };
    };
  }
]
