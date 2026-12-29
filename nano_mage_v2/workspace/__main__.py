import argparse

from chat.web import serve


def main():
    parser = argparse.ArgumentParser(description="Start the local NanoMage desktop workspace.")
    parser.add_argument("--port", type=int, default=8792)
    serve(parser.parse_args().port, "fast", workspace=True)


if __name__ == "__main__":
    main()
