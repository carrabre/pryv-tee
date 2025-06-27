import os
import re

from dotenv import dotenv_values, load_dotenv

load_dotenv()
# Assign environment variables; "posix" == Docker.
config = os.environ if os.path.exists("/.dockerenv") else dotenv_values(".env")


def multireplace(text: str, rep: dict[str, str]):
    """
    See also:
        https://stackoverflow.com/a/6117124
    """

    rep = dict((re.escape(k), v) for k, v in rep.items())
    pattern = re.compile("|".join(rep.keys()))
    return pattern.sub(lambda m: rep[re.escape(m.group(0))], text)


def swap_dict_keys_values(key_values_dict: dict[str, str]):
    return dict((v, k) for k, v in key_values_dict.items())
