"""Starts the installed app. build.ps1 copies this to app\\main.py.

It keeps that name because shortcuts people pinned under older versions point
straight at it.
"""

from deckmanager.main import main

main()
