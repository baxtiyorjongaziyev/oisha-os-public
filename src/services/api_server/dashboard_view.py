"""HTML renderer for the Client Dashboard MVP page."""
from __future__ import annotations


def render_client_dashboard_html(first_name: str, role: str) -> str:
    """Render the client dashboard Kanban HTML."""
    capi_btn = (
        '<a href="/api/marketing/capi/console" style="color:#2563eb;background:#eff6ff;'
        'padding:6px 14px;border-radius:6px;text-decoration:none;font-size:0.85rem;'
        'font-weight:600;margin-right:8px;border:1px solid #bfdbfe">🎯 CAPI Paneli</a>'
        if role in {"owner", "admin", "targetolog"}
        else ""
    )

    return f"""
    <!DOCTYPE html>
    <html lang="uz">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Oisha-OS | {first_name}</title>
        <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet">
        <style>
            :root {{
                --primary: #2563eb;
                --primary-hover: #1d4ed8;
                --bg: #f3f4f6;
                --card-bg: #ffffff;
                --text: #1f2937;
                --text-light: #6b7280;
                --success: #10b981;
                --warning: #f59e0b;
                --danger: #ef4444;
            }}
            * {{ margin: 0; padding: 0; box-sizing: border-box; font-family: 'Inter', sans-serif; }}
            body {{ background-color: var(--bg); color: var(--text); }}

            /* Navbar */
            header {{ background: var(--card-bg); padding: 1rem 2rem; box-shadow: 0 1px 3px rgba(0,0,0,0.1); display: flex; justify-content: space-between; align-items: center; position: sticky; top: 0; z-index: 10; }}
            .logo {{ font-weight: 700; font-size: 1.25rem; color: var(--primary); display: flex; align-items: center; gap: 0.5rem; }}
            .user-profile {{ display: flex; align-items: center; gap: 1rem; }}
            .avatar {{ width: 36px; height: 36px; background: var(--primary); color: white; border-radius: 50%; display: flex; align-items: center; justify-content: center; font-weight: 600; }}

            /* Main Content */
            main {{ padding: 2rem; max-width: 1200px; margin: 0 auto; }}
            .welcome {{ margin-bottom: 2rem; }}
            .welcome h1 {{ font-size: 1.8rem; margin-bottom: 0.5rem; }}
            .welcome p {{ color: var(--text-light); }}

            /* Kanban Board */
            .kanban-board {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 1.5rem; align-items: start; }}
            .column {{ background: var(--card-bg); border-radius: 0.75rem; padding: 1.5rem; box-shadow: 0 1px 3px rgba(0,0,0,0.1); min-height: 400px; }}
            .column-header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 1.5rem; padding-bottom: 0.75rem; border-bottom: 2px solid var(--bg); font-weight: 600; }}
            .count-badge {{ background: var(--bg); padding: 0.25rem 0.75rem; border-radius: 1rem; font-size: 0.875rem; color: var(--text-light); }}

            /* Task Cards */
            .task-card {{ background: var(--bg); padding: 1rem; border-radius: 0.5rem; margin-bottom: 1rem; border: 1px solid #e5e7eb; transition: transform 0.2s, box-shadow 0.2s; cursor: pointer; }}
            .task-card:hover {{ transform: translateY(-2px); box-shadow: 0 4px 6px rgba(0,0,0,0.05); }}
            .task-title {{ font-weight: 600; margin-bottom: 0.5rem; font-size: 0.95rem; }}
            .task-meta {{ display: flex; justify-content: space-between; align-items: center; font-size: 0.75rem; color: var(--text-light); margin-top: 1rem; }}
            .priority-tag {{ padding: 0.15rem 0.5rem; border-radius: 0.25rem; font-weight: 500; }}
            .priority-high {{ background: #fee2e2; color: var(--danger); }}
            .priority-medium {{ background: #fef3c7; color: var(--warning); }}
            .priority-low {{ background: #d1fae5; color: var(--success); }}

            /* Empty State */
            .empty-state {{ text-align: center; padding: 2rem; color: var(--text-light); font-size: 0.9rem; }}

            /* FAB */
            .fab {{ position: fixed; bottom: 2rem; right: 2rem; width: 56px; height: 56px; background: var(--primary); color: white; border-radius: 50%; display: flex; align-items: center; justify-content: center; font-size: 1.5rem; box-shadow: 0 4px 12px rgba(37,99,235,0.4); cursor: pointer; transition: transform 0.2s; border: none; }}
            .fab:hover {{ transform: scale(1.05); background: var(--primary-hover); }}

            @media (max-width: 768px) {{
                .kanban-board {{ grid-template-columns: 1fr; }}
                main {{ padding: 1rem; }}
            }}
        </style>
    </head>
    <body>
        <header>
            <div class="logo">
                <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 2 7 12 12 22 7 12 2"></polygon><polyline points="2 17 12 22 22 17"></polyline><polyline points="2 12 12 17 22 12"></polyline></svg>
                Oisha-OS
            </div>
            <div class="user-profile">
                {capi_btn}
                <span style="font-weight: 500; font-size: 0.9rem;">{first_name}</span>
                <div class="avatar">{first_name[0].upper()}</div>
            </div>
        </header>

        <main>
            <div class="welcome">
                <h1>Xush kelibsiz, {first_name}!</h1>
                <p>Loyihalaringiz va vazifalaringiz shu yerda boshqariladi.</p>
            </div>

            <div class="kanban-board">
                <!-- Bajarilmoqda -->
                <div class="column">
                    <div class="column-header">
                        <span style="color: var(--primary);">Jarayonda (In Progress)</span>
                        <span class="count-badge" id="count-progress">0</span>
                    </div>
                    <div id="col-progress" class="task-list">
                        <div class="empty-state">Vazifalar yoʻq</div>
                    </div>
                </div>

                <!-- Kutilmoqda -->
                <div class="column">
                    <div class="column-header">
                        <span style="color: var(--warning);">Mijoz Tasdigʻida</span>
                        <span class="count-badge" id="count-review">0</span>
                    </div>
                    <div id="col-review" class="task-list">
                        <div class="empty-state">Vazifalar yoʻq</div>
                    </div>
                </div>

                <!-- Bajarildi -->
                <div class="column">
                    <div class="column-header">
                        <span style="color: var(--success);">Tugatilgan</span>
                        <span class="count-badge" id="count-done">0</span>
                    </div>
                    <div id="col-done" class="task-list">
                        <div class="empty-state">Vazifalar yoʻq</div>
                    </div>
                </div>
            </div>
        </main>

        <script>
            // MVP script for future API connection
            document.addEventListener('DOMContentLoaded', () => {{
                console.log("Dashboard loaded for role: {role}");
                // Future: fetch('/api/tasks') and render
            }});
        </script>
    </body>
    </html>
    """
