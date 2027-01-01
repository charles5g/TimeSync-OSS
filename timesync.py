"""Command-line entry point for the TimeSync engine bundle."""
import os
import sys


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print("Usage: timesync {scan,build,export,estimate,sync,selftest,version} ...")
        return
    command = args.pop(0)
    if command in ("scan", "build"):
        from export.folder_sync import main as folder_main
        return folder_main([command, *args])
    if command == "export":
        from export.app_export import main as export_main
        return export_main(args)
    if command == "sync":
        from export.manual_timeline import main as timeline_main
        return timeline_main(args, default_mode="sync")
    if command == "estimate":
        from engine.manual_sync import main as estimate_main
        return estimate_main(args)
    if command == "version":
        from engine.runtime import BUILD_VERSION
        print(BUILD_VERSION)
        return
    if command == "selftest":
        from engine.selftest import main as selftest_main
        return selftest_main(args)
    raise SystemExit(f"Unknown command: {command}")


if __name__ == "__main__":
    from multiprocessing import freeze_support
    freeze_support()
    destination = os.environ.get("TIMESYNC_DIAGNOSTIC", "")
    args = sys.argv[1:]
    if len(args) >= 3 and args[0] == "--diagnostic":
        _, destination, *args = args
    if destination:
        os.environ["TIMESYNC_DIAGNOSTIC"] = destination
        from engine.diagnostics import write_exception

        try:
            main(args)
        except SystemExit as error:
            if error.code:
                write_exception(destination, error)
            raise
        except KeyboardInterrupt as error:
            write_exception(destination, error)
            raise SystemExit(130) from None
        except Exception as error:
            write_exception(destination, error)
            raise SystemExit(1) from None
    else:
        main()
