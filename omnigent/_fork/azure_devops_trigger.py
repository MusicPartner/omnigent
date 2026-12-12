"""Azure DevOps automation trigger names the server recognises.

The web template lives in ``web/src/components/scheduled/azureDevOpsTrigger.ts``, behind the
``azure_devops_server`` flag. Keep these names in sync with its ``AZURE_DEVOPS_SERVICE_NAMES``
and ``AZURE_DEVOPS_TRIGGER_SOURCE``. The upstream lists in ``schedule.py`` and ``telemetry.py``
spread these in, so the server reads the prompt opening and the template id of a trigger.
"""

# The service name in the prompt's opening line, e.g. "This automation watches Azure DevOps".
FORK_TRIGGER_SERVICE_NAMES: tuple[str, ...] = ("Azure DevOps",)

# The template id the web sends for an Azure DevOps automation, for telemetry.
FORK_AUTOMATION_TEMPLATE_IDS: tuple[str, ...] = ("azure_devops",)
