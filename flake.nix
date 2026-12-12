{
  description = "Beamer desktop app and named server, built from source";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];
      forAllSystems = nixpkgs.lib.genAttrs systems;
      version = builtins.replaceStrings [ "\n" "\r" ] [ "" "" ] (builtins.readFile ./VERSION);
      packageFor = system:
        let
          pkgs = import nixpkgs { inherit system; };
          pythonEnv = pkgs.python3.withPackages (python: with python; [
            cryptography
            jeepney
            packaging
            pynacl
            pyside6
            secretstorage
            segno
            six
            python-xlib
          ]);
          gst = with pkgs.gst_all_1; [ gstreamer gst-plugins-base gst-plugins-good gst-plugins-bad ];
          runtimeLibs = gst ++ [
            pkgs.qt6.qtbase
            pkgs.qt6.qtsvg
            pkgs.qt6.qtwayland
            pkgs.xorg.libX11
            pkgs.xorg.libXrandr
            pkgs.xorg.libxcb
            pkgs.libei
            pkgs.libxkbcommon
          ];
          qtPluginPath = pkgs.lib.makeSearchPath "lib/qt-6/plugins" [
            pkgs.qt6.qtbase
            pkgs.qt6.qtsvg
            pkgs.qt6.qtwayland
          ];
          native = pkgs.stdenv.mkDerivation {
            pname = "beamer-linux-native";
            inherit version;
            src = self;
            nativeBuildInputs = [ pkgs.cmake pkgs.pkg-config ];
            buildInputs = gst ++ [ pkgs.qt6.qtbase pkgs.xorg.libX11 pkgs.xorg.libXrandr pkgs.libei pkgs.libxkbcommon ];
            dontUseCmakeConfigure = true;
            dontWrapQtApps = true;
            buildPhase = ''
              runHook preBuild
              cmake -S native/headless_viewer_linux -B build -DCMAKE_BUILD_TYPE=Release
              cmake --build build --parallel 2
              runHook postBuild
            '';
            installPhase = ''
              runHook preInstall
              install -Dm755 build/libheadless-viewer.so $out/lib/libheadless-viewer.so
              install -Dm755 build/phone-video-gst.so $out/lib/phone-video-gst.so
              runHook postInstall
            '';
          };
          appFor = privateTest: pkgs.stdenv.mkDerivation {
            pname = "beamer";
            inherit version;
            src = self;
            nativeBuildInputs = [ pkgs.makeWrapper ];
            dontBuild = true;
            installPhase = ''
              runHook preInstall
              ${pythonEnv}/bin/python packaging/linux/install_source.py \
                --prefix "$out" --native-dir "${native}/lib" --python "${pythonEnv}/bin/python" \
                ${pkgs.lib.optionalString privateTest "--private-test"}
              wrapProgram "$out/bin/beamer" \
                --set AUD1_OPUS_LIBRARY "${pkgs.libopus}/lib/libopus.so.0" \
                --prefix LD_LIBRARY_PATH : "${pkgs.lib.makeLibraryPath runtimeLibs}" \
                --prefix GST_PLUGIN_SYSTEM_PATH_1_0 : "${pkgs.lib.makeSearchPath "lib/gstreamer-1.0" gst}" \
                --set GST_PLUGIN_SCANNER_1_0 "${pkgs.gst_all_1.gstreamer}/libexec/gstreamer-1.0/gst-plugin-scanner" \
                --prefix QT_PLUGIN_PATH : "${qtPluginPath}" \
                --suffix PATH : "${pkgs.lib.makeBinPath [ pkgs.pipewire pkgs.wl-clipboard ]}"
              wrapProgram "$out/bin/beamerd" \
                --prefix LD_LIBRARY_PATH : "${pkgs.lib.makeLibraryPath runtimeLibs}"
              runHook postInstall
            '';
            dontStrip = true;
            meta = {
              description = "Share one keyboard and mouse between paired computers";
              homepage = "https://kalkmancode.co.uk/beamer";
              platforms = systems;
              license = pkgs.lib.licenses.gpl3Only;
              mainProgram = "beamer";
            };
          };
          app = appFor false;
          qualification = appFor true;
        in { inherit app native qualification; };
      homeManagerModule = { config, lib, pkgs, ... }:
        let
          cfg = config.services.beamer;
          hostSystem = pkgs.stdenv.hostPlatform.system;
          defaultPackage =
            if builtins.hasAttr hostSystem self.packages
            then self.packages.${hostSystem}.default
            else throw "Beamer is only packaged for ${builtins.concatStringsSep ", " systems}";
        in {
          options.services.beamer = {
            enable = lib.mkEnableOption "Beamer keyboard, mouse and clipboard sharing";
            package = lib.mkOption {
              type = lib.types.package;
              default = defaultPackage;
              defaultText = lib.literalExpression "inputs.beamer.packages.\${pkgs.stdenv.hostPlatform.system}.default";
              description = "The Beamer package to install and run.";
            };
            startHidden = lib.mkOption {
              type = lib.types.bool;
              default = true;
              description = "Start Beamer hidden in the system tray (--hidden).";
            };
            extraArgs = lib.mkOption {
              type = lib.types.listOf lib.types.str;
              default = [];
              description = "Additional command-line arguments passed to beamer.";
            };
            systemdTarget = lib.mkOption {
              type = lib.types.str;
              default = "graphical-session.target";
              description = "Systemd user target that starts the Beamer desktop service.";
            };
          };

          config = lib.mkIf cfg.enable {
            home.packages = [ cfg.package ];

            systemd.user.services.beamer = {
              Unit = {
                Description = "Beamer keyboard, mouse and clipboard sharing";
                PartOf = [ cfg.systemdTarget ];
                After = [ cfg.systemdTarget ];
              };
              Service = {
                ExecStart = lib.escapeShellArgs (
                  [ "${cfg.package}/bin/beamer" ]
                  ++ lib.optional cfg.startHidden "--hidden"
                  ++ cfg.extraArgs
                );
                Restart = "on-failure";
                RestartSec = 3;
              };
              Install = {
                WantedBy = [ cfg.systemdTarget ];
              };
            };
          };
        };
    in {
      packages = forAllSystems (system:
        let built = packageFor system;
        in {
          default = built.app;
          beamer = built.app;
          linux-native = built.native;
          qualification = built.qualification;
        });

      apps = forAllSystems (system:
        let built = packageFor system;
        in {
          default = {
            type = "app";
            program = "${built.app}/bin/beamer";
          };
          beamer = {
            type = "app";
            program = "${built.app}/bin/beamer";
          };
          beamerd = {
            type = "app";
            program = "${built.app}/bin/beamerd";
          };
        });

      homeManagerModules = {
        default = homeManagerModule;
        beamer = homeManagerModule;
      };
    };
}
