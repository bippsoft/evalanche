let
  stub =
    name:
    derivation {
      inherit name;
      system = "x";
      builder = "/bin/sh";
    };
in
{
  # Hints of every field kind.
  greeter = {
    modules = [ ./greeter.nix ];
    specialArgs.pkgs.hello = stub "hello";
    hints = {
      options = {
        "services.greeter.port" = {
          range = [
            1
            1024
          ];
          edges = [
            80
            443
          ];
        };
        "services.greeter.hosts".oneOf = [
          [ "a" ]
          [
            "b"
            "c"
          ]
        ];
        "services.greeter.package".oneOf = [
          (stub "pinned")
          { nix = "pkgs.hello"; }
        ];
        "services.greeter.extraSettings".value = {
          nix = "{ inherit (config.services.greeter) port; }";
        };
        "services.greeter.legacyName".define = "never";
        "services.greeter.alwaysOn".define = "always";
        "users.users" = {
          keys = [
            "root"
            "alice"
          ];
          size = [
            1
            2
          ];
        };
        "services.pair".python = "pair";
      };
      types = {
        intBetween.range = [
          1
          10
        ];
        myMergeType = {
          python = "my_merge_type";
          orderIndependent = true;
        };
        str.edges = [ "hint-edge" ];
      };
      expect = [
        {
          message = "never thrown";
          option = "services.greeter.rendered";
        }
      ];
      python = ./hints.py;
    };
  };

  # The only failure is the throw that the `expect` entry silences.
  expect = {
    modules = [ ./expect.nix ];
    hints.expect = [
      {
        message = "services\\.greeter: hosts must not be empty";
        option = "services.greeter.rendered";
        at = "expect.nix";
      }
    ];
  };
}
