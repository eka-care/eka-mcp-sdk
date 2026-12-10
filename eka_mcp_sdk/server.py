import os
import json
import argparse
import logging
from fastmcp import FastMCP
from fastmcp.dependencies import CurrentContext
from fastmcp.server.context import Context
from fastmcp.server.middleware import Middleware, MiddlewareContext
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from eka_mcp_sdk.config.settings import settings
from eka_mcp_sdk.tools.doctor_tools import register_doctor_tools
from eka_mcp_sdk.tools.abha_tools import register_abha_tools

logger = logging.getLogger(__name__)


class WorkspaceToolFilter(Middleware):
    """Filter the listed tools to those allowed for the caller's workspace.

    Replaces the previous ``_list_tools`` monkeypatch with FastMCP's supported
    middleware hook. Runs within the request context, so workspace resolution
    from HTTP headers works as before. Fails open (returns all tools) if the
    workspace has no configured allowlist.
    """

    async def on_list_tools(self, context: MiddlewareContext, call_next):
        all_tools = await call_next(context)
        try:
            from eka_mcp_sdk.utils.workspace_utils import get_workspace_id

            workspace_id = get_workspace_id() or "ekaemr"
            workspace_tools = settings.workspace_tools_dict
            if isinstance(workspace_tools, str):
                workspace_tools = json.loads(workspace_tools)

            allowed_tool_names = set(workspace_tools.get(workspace_id) or [])
            if not allowed_tool_names:
                return all_tools

            filtered_tools = [t for t in all_tools if t.name in allowed_tool_names]
            logger.info(
                f"Workspace '{workspace_id}': Listed {len(filtered_tools)}/{len(all_tools)} tools"
            )
            return filtered_tools
        except Exception as e:
            logger.warning(f"Error filtering tools by workspace: {e}, returning all tools")
            return all_tools


# Tools that are registered but intentionally not exposed yet (internal or
# "basic" variants superseded by their comprehensive counterparts). In
# FastMCP 3.x, per-tool `enabled=False` is replaced by server.disable().
_DISABLED_TOOLS = {
    "get_prescription_details_basic",
    "get_appointment_details_basic",
    "get_appointment_details_enriched",
    "get_patient_appointments_enriched",
    "show_appointments_enriched",
    "update_appointment",
    "get_doctor_services",
    "get_comprehensive_doctor_profile",
    "get_comprehensive_clinic_profile",
}


def create_mcp_server() -> FastMCP:
    """Create and configure the MCP server."""
    
    mcp = FastMCP(
        name="Eka.care EMR API Server",
        version="0.1.0",
        website_url="https://www.eka.care",
        instructions="""
            This is the Eka.care EMR API Server. It is used to manage the Eka.care EMR system.
            Provides capabilities to manage appointments, prescriptions, and patient records.
            Give abilities to quickly ask questions about the patient's health and medical history.
            Answer practice related questions such as patient demographics, appointment history, prescription history, etc.
        """)
    
    
    @mcp.tool(title="Server Info")
    async def get_server_info(ctx: Context = CurrentContext()) -> dict:
        """
        Get server information and configuration.
        
        Returns:
            Server configuration and status information
        """
        await ctx.info("Fetching server information")
        await ctx.debug(f"API Base URL: {settings.api_base_url}")
        
        return {
            "server_name": "Eka.care Healthcare API Server",
            "version": "0.1.0",
            "api_base_url": settings.api_base_url,
            "client_id": settings.client_id,
            "available_modules": ["Doctor Tools", "Patient Tools", "Appointment Tools", "Assessment Tools"],
            "status": "running"
        }
    
    @mcp.custom_route("/health", methods=["GET"])
    async def health_check(request: Request) -> PlainTextResponse:
        return PlainTextResponse("OK")

    # Register all tool modules
    register_doctor_tools(mcp)
    register_abha_tools(mcp)

    # Keep internal/basic variants registered but hidden (replaces enabled=False)
    mcp.disable(names=_DISABLED_TOOLS, components={"tool"})

    # Filter listed tools per workspace via supported middleware hook
    mcp.add_middleware(WorkspaceToolFilter())

    return mcp


def main():
    """Main entry point for the MCP server."""
    parser = argparse.ArgumentParser(description="Eka.care MCP Server")
    parser.add_argument(
        "--transport", 
        choices=["stdio", "http"], 
        default="stdio",
        help="Transport type: stdio (default) or http"
    )
    parser.add_argument(
        "--host",
        default="localhost",
        help="Host for HTTP transport (default: localhost)"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8888,
        help="Port for HTTP transport (default: 8888)"
    )
    
    args = parser.parse_args()
    
    logger.info(f"Starting Eka.care MCP Server with {args.transport} transport...")

    # Over stdio the server runs on the user's own machine, so a file path
    # names the user's file. Must be set before the tools are registered.
    if args.transport == "stdio":
        settings.allow_local_files = True

    mcp = create_mcp_server()

    if args.transport == "http" and settings.public_base_url:
        # Dev: links kept in memory, fine for this single process.
        from key_value.aio.stores.memory import MemoryStore
        from eka_mcp_sdk.services.upload_links import enable_upload_links

        enable_upload_links(mcp, MemoryStore(), settings.public_base_url)

    if args.transport == "http":
        logger.info(f"Running HTTP server on {args.host}:{args.port}")
        mcp.run(transport="http", host=args.host, port=args.port, stateless_http=True)
    else:
        logger.info("Running with stdio transport")
        mcp.run()


if __name__ == "__main__":
    main()
