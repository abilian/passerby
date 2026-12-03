"""Litestar route handlers."""

from __future__ import annotations

from .account import AccountController
from .admin import AdminController
from .annotations import AnnotationsController
from .api import ApiController
from .attention import AttentionController
from .auth import AuthController
from .dashboard import DashboardController
from .filtering import FilteringController
from .goals import GoalsController
from .home import HomeController
from .mcp import McpController
from .members import InvitationsController, MembersController
from .projects import ProjectsController
from .public import PublicController
from .reports import ReportsController
from .share import ReportStopController, ShareController
from .sharing import SharingController
from .tracker import TrackerController
from .visits import VisitsController

ROUTE_HANDLERS = [
    HomeController,
    AnnotationsController,
    AttentionController,
    TrackerController,
    AuthController,
    DashboardController,
    ProjectsController,
    ReportsController,
    VisitsController,
    FilteringController,
    SharingController,
    MembersController,
    InvitationsController,
    GoalsController,
    AccountController,
    AdminController,
    ApiController,
    ShareController,
    ReportStopController,
    PublicController,
    McpController,
]

__all__ = [
    "ROUTE_HANDLERS",
    "AccountController",
    "AdminController",
    "AnnotationsController",
    "ApiController",
    "AttentionController",
    "AuthController",
    "DashboardController",
    "FilteringController",
    "GoalsController",
    "HomeController",
    "InvitationsController",
    "McpController",
    "MembersController",
    "ProjectsController",
    "PublicController",
    "ReportStopController",
    "ReportsController",
    "ShareController",
    "SharingController",
    "TrackerController",
    "VisitsController",
]
