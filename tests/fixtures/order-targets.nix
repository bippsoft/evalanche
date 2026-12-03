# The custom type `odd` from `modules/order.nix` with a value hint, without
# and with `orderIndependent`.
{
  unknown = {
    modules = [ ./modules/order.nix ];
    hints.types.odd.oneOf = [
      1
      3
    ];
  };

  known = {
    modules = [ ./modules/order.nix ];
    hints.types.odd = {
      oneOf = [
        1
        3
      ];
      orderIndependent = true;
    };
  };
}
