"""Tiny sample Flask app for the AgentHub Phase 6 end-to-end demo."""

from __future__ import annotations

from flask import Flask, jsonify


def create_demo_app() -> Flask:
    app = Flask(__name__)

    @app.get("/")
    def index():
        return jsonify({"service": "agenthub-demo", "message": "Hello from AgentHub Demo"})

    return app


app = create_demo_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5050)
