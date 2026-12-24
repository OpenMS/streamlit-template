import streamlit as st
import streamlit.components.v1 as st_components

from streamlit.source_util import page_icon_and_name
from pathlib import Path

import hashlib
import random
import string
import os

def calc_md5(string : str):
    return hashlib.md5(string.encode()).hexdigest() 

def get_pages():
    return st.runtime.get_pages()

def set_pages(pages : dict):
    st.runtime.set_pages(pages)

def delete_all_pages(main_script_path_str: str) -> None:
    """
    Delete all pages except the main page from an app's configuration.

    Args:
        main_script_path_str (str): The name of the main page, typically the app's name.

    Returns:
        None

    """
    # Get all pages from the app's configuration
    current_pages = get_pages()

    # Create a list to store keys pages to delete
    keys_to_delete = []

    # Iterate over all pages and add keys to delete list if the desired page is found
    for key, value in current_pages.items():
        if value["page_name"] != main_script_path_str:
            keys_to_delete.append(key)

    # Delete the keys from current pages
    for key in keys_to_delete:
        del current_pages[key]

    # Refresh the pages configuration
    set_pages(current_pages)


def delete_page(main_script_path_str: str, page_name: str) -> None:
    """
    Delete a specific page from an app's configuration.

    Args:
        main_script_path_str (str): The name of the main page, typically the app's name.
        page_name (str): The name of the page to be deleted.

    Returns:
        None
    """
    # Get all pages
    current_pages = get_pages()

    # Iterate over all pages and delete the desired page if found
    for key, value in current_pages.items():
        if value["page_name"] == page_name:
            del current_pages[key]

    # Refresh the pages configuration
    set_pages(current_pages)


def restore_all_pages(main_script_path_str: str) -> None:
    """
    restore all pages found in the "content" directory to an app's configuration.

    Args:
        main_script_path_str (str): The name of the main page, typically the app's name.

    Returns:
        None
    """
    # Get all pages
    pages = get_pages()

    # Obtain the path to the main script
    main_script_path = Path(main_script_path_str)

    # Define the directory where pages are stored
    pages_dir = main_script_path.parent / "content"

    # To store the pages for later, to add in ascending order
    pages_temp = []

    # Iterate over all .py files in the "content" directory
    for script_path in pages_dir.glob("*.py"):
        # append path with file name
        script_path_str = str(script_path.resolve())

        # Calculate the MD5 hash of the script path
        psh = calc_md5(script_path_str)

        # Obtain the page icon and name
        pi, pn = page_icon_and_name(script_path)

        # Extract the index from the page name
        index = int(os.path.basename(script_path.stem).split("_")[0])

        # Add the page data to the temporary list
        pages_temp.append(
            (
                index,
                {
                    "page_script_hash": psh,
                    "page_name": pn,
                    "icon": pi,
                    "script_path": script_path_str,
                },
            )
        )

    # Sort the pages_temp list by index in ascending order as defined in pages folder e-g 0_, 1_ etc
    pages_temp.sort(key=lambda x: x[0])

    # Add pages
    for index, page_data in pages_temp:
        # Add the new page configuration
        pages[page_data["page_script_hash"]] = {
            "page_script_hash": page_data["page_script_hash"],
            "page_name": page_data["page_name"],
            "icon": page_data["icon"],
            "script_path": page_data["script_path"],
        }

    # Refresh the page configuration
    set_pages(pages)


def add_page(main_script_path_str: str, page_name: str) -> None:
    """
    Add a new page to an app's configuration.

    Args:
        main_script_path_str (str): The name of the main page, typically the app's name.
        page_name (str): The name of the page to be added.

    Returns:
        None
    """
    # Get all pages
    pages = get_pages()

    # Obtain the path to the main script
    main_script_path = Path(main_script_path_str)

    # Define the directory where pages are stored
    pages_dir = main_script_path.parent / "content"

    # Find the script path corresponding to the new page
    script_path = [f for f in pages_dir.glob("*.py") if f.name.find(page_name) != -1][0]
    script_path_str = str(script_path.resolve())

    # Calculate the MD5 hash of the script path
    psh = calc_md5(script_path_str)

    # Obtain the page icon and name
    pi, pn = page_icon_and_name(script_path)

    # Add the new page configuration
    pages[psh] = {
        "page_script_hash": psh,
        "page_name": pn,
        "icon": pi,
        "script_path": script_path_str,
    }

    # Refresh the page configuration
    set_pages(pages)


length_captcha = 5
width = 400
height = 180


# define the function for the captcha control
_OFF = {"0", "false", "no", "off"}


def captcha_enabled(settings: dict | None = None, environ=None) -> bool:
    """Whether this deployment asks visitors for the captcha.

    On by default. ``"captcha": {"enabled": false}`` in settings.json turns it
    off for a build, and the environment variable ``CAPTCHA_ENABLED`` (``false``,
    ``0``, ``no`` or ``off``; anything else means on) overrides the setting per
    deployment, so one instance of an image (a demo site) can run without it
    while every other instance keeps it. It turns off the whole deployment's
    captcha, for every visitor alike; the consent banner stays.
    """
    environ = os.environ if environ is None else environ
    value = environ.get("CAPTCHA_ENABLED")
    if value is not None and value.strip() != "":
        return value.strip().lower() not in _OFF
    captcha = (settings or {}).get("captcha") or {}
    return bool(captcha.get("enabled", True))


def tracking_services(settings: dict) -> dict:
    """The analytics services this deployment asks the visitor's consent for.

    Online only: a local app (the desktop app among them) tracks nothing.
    Returns the keyword arguments of the consent banner, all False when no
    service is enabled.
    """
    analytics = (settings or {}).get("analytics") or {}
    online = bool((settings or {}).get("online_deployment"))

    def enabled(name: str) -> bool:
        return online and bool((analytics.get(name) or {}).get("enabled"))

    return {
        "google_analytics": enabled("google-analytics"),
        "piwik_pro": enabled("piwik-pro"),
        "matomo": enabled("matomo"),
    }


def consent_control(privacy_policy_url: str = "", block: bool = True) -> None:
    """Ask an online visitor for tracking consent, once per session.

    Called by page_setup() on every page, whether or not the page asks for the
    captcha, so the visitor is asked on the first page they open (usually the
    front page) and their choice holds for the session. Nothing is tracked
    before they answer, and only the services they accept afterwards
    (page_setup() reads ``tracking_consent``). Returns at once in the local
    app, when no analytics service is enabled, or once the visitor answered.

    ``block=True`` stops the page until the visitor answers (the analysis
    pages, which then ask for the captcha). With ``block=False`` the banner is
    shown and the page is drawn below it, so a page that only explains the app
    stays usable when the banner cannot load (its script blocked or its server
    unreachable); the answer reruns the page once it comes.
    """
    services = tracking_services(st.session_state.settings)
    if not any(services.values()):
        return
    if st.session_state.get("tracking_consent") is not None:
        return
    consent_component = st_components.declare_component(
        "gdpr_consent", path=Path("gdpr_consent")
    )
    with st.spinner():
        # Ask for consent
        st.session_state.tracking_consent = consent_component(
            **services, privacy_policy=privacy_policy_url
        )
    if st.session_state.tracking_consent is not None:
        # Consent choice was made
        st.rerun()
    if block:
        # No response by user yet
        st.stop()


def captcha_control(privacy_policy_url: str = ""):
    """
    Control and verification of a CAPTCHA to ensure the user is not a robot.

    This function implements CAPTCHA control to verify that the user is not a robot.
    It displays a CAPTCHA image and prompts the user to enter the corresponding text.
    If the entered text matches the CAPTCHA, the control is set to True; otherwise, it remains False.

    If the CAPTCHA is incorrect, it is regenerated and the control state is set to False.
    This function also handles user interactions and reruns the Streamlit app accordingly.

    The CAPTCHA text is generated as a session state and should not change during refreshes.

    Args:
        privacy_policy_url (str, optional): URL shown as the privacy policy link
            in the GDPR consent banner. Defaults to "".

    Returns:
        None
    """
    # The tracking consent comes first and does not depend on the captcha;
    # page_setup() asks for it on every page, this keeps callers of
    # captcha_control() alone asking for it too.
    consent_control(privacy_policy_url=privacy_policy_url)

    # control if the captcha is correct
    if "controllo" not in st.session_state or st.session_state["controllo"] == False:
        
        if not captcha_enabled(st.session_state.settings):
            # This deployment runs without a captcha (settings or CAPTCHA_ENABLED)
            st.session_state["controllo"] = True
            return

        st.title("Make sure you are not a robot🤖")

        # define the session state for control if the captcha is correct
        st.session_state["controllo"] = False

        # define the session state for the captcha text because it doesn't change during refreshes
        if "Captcha" not in st.session_state:
            st.session_state["Captcha"] = "".join(
                random.choices(string.ascii_uppercase + string.digits, k=length_captcha)
            ).replace("0", "A").replace("O", "B")

        col1, _ = st.columns(2)
        with col1.form("captcha-form"):
            # setup the captcha widget
            st.info(
                "Please enter the captcha as text. Note: If your captcha is not accepted, you might need to disable your ad blocker."
            )
            # Only for a captcha that is shown: importing it took 0.4 to 1 s of
            # every first page, local apps included, which never show one
            from captcha.image import ImageCaptcha

            image = ImageCaptcha(width=width, height=height)
            data = image.generate(st.session_state["Captcha"])
            st.image(data)
            c1, c2 = st.columns([70, 30])
            capta2_text = st.empty()
            capta2_text = c1.text_input("Enter captcha text", max_chars=5, key="captcha_input")
            c2.markdown("##")
            if c2.form_submit_button("Verify the code", type="primary"):
                capta2_text = capta2_text.replace(" ", "")
                # if the captcha is correct, the controllo session state is set to True
                if st.session_state["Captcha"].lower() == capta2_text.lower().strip():
                    del st.session_state["Captcha"]
                    if "captcha_input" in st.session_state:
                        del st.session_state["captcha_input"]
                    col1.empty()
                    st.session_state["controllo"] = True
                    st.rerun()
                else:
                    # if the captcha is wrong, the controllo session state is set to False and the captcha is regenerated
                    st.error("🚨 CAPTCHA is wrong")
                    del st.session_state["Captcha"]
                    del st.session_state["controllo"]
                    if "captcha_input" in st.session_state:
                        del st.session_state["captcha_input"]
                    st.rerun()
            else:
                # wait for the button click
                st.stop()
