"""Litestar route handlers."""

from __future__ import annotations

from .account import AccountController
from .admin import AdminController
from .api import ApiController
from .auth import AuthController
from .dashboard import DashboardController
from .home import HomeController
from .projects import ProjectsController
from .share import ShareController
from .tracker import TrackerController

ROUTE_HANDLERS = [
    HomeController,
    TrackerController,
    AuthController,
    DashboardController,
    ProjectsController,
    AccountController,
    AdminController,
    ApiController,
    ShareController,
]

__all__ = [
    "ROUTE_HANDLERS",
    "AccountController",
    "AdminController",
    "ApiController",
    "AuthController",
    "DashboardController",
    "HomeController",
    "ProjectsController",
    "ShareController",
    "TrackerController",
]
