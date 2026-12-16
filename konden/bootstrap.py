"""Provider composition for a Session host."""
from konden.llm.connections import ModelConnections
from konden.paths import KondenHome
from thinllm import create_client


def model_connections(home: KondenHome) -> ModelConnections:
    return ModelConnections(home.connections_path, client_factory=create_client)
