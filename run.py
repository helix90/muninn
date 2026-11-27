#!/usr/bin/env python3
"""
Muninn - Automation Platform
Main application entry point
"""

import os
from app import create_app

# Create application instance
app = create_app(os.environ.get('FLASK_ENV', 'development'))

if __name__ == '__main__':
    app.run(
        host=os.environ.get('FLASK_HOST', '0.0.0.0'),
        port=int(os.environ.get('FLASK_PORT', 5000)),
        # Off unless explicitly enabled: the Werkzeug debugger allows code execution
        debug=os.environ.get('FLASK_DEBUG', 'False').lower() == 'true'
    ) 