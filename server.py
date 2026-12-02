"""WSGI entry point: gunicorn server:app"""

from pidrive import create_app

app = create_app()
