class IngestionSessionNotFoundError(LookupError):
    def __init__(self) -> None:
        super().__init__("Ingestion session was not found.")
