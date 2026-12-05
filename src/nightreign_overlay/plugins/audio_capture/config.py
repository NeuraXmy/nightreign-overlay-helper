from nightreign_overlay.core.config import ChoiceOption, ConfigGroup, StringOption

DEFAULT_PROCESS = "nightreign.exe"


class AudioCaptureConfig(ConfigGroup):
    mode = ChoiceOption("process", ("process", "endpoint"))
    process = StringOption("")
    endpoint = StringOption("")
