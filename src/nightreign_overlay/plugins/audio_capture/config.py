from nightreign_overlay.core.config import BoolOption, ChoiceOption, ConfigGroup, StringOption

DEFAULT_PROCESS = "nightreign.exe"


class AudioCaptureConfig(ConfigGroup):
    collection_enabled = BoolOption(True)
    mode = ChoiceOption("process", ("process", "endpoint"))
    process = StringOption("")
    endpoint = StringOption("")
