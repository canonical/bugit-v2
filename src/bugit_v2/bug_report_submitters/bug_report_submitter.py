import abc
from collections.abc import Generator, Mapping
from dataclasses import dataclass
from pathlib import Path

from textual.screen import ModalScreen

from bugit_v2.models.attachment_request import AttachmentRequest
from bugit_v2.models.bug_report import BugReport, Severity


@dataclass(slots=True, frozen=True)
class AdvanceMessage:
    """
    Indicates to the submission screen that the progress bar
    should be advanced when this message appears
    """

    message: str


class BugReportSubmitter[TAuth](abc.ABC):
    """The bug report submitter interface"""

    # name of the submitter, used in the credential cache file name
    # should not contain spaces and slashes
    name: str
    # a pretty name for display. If None, self.name will be used
    display_name: str | None = None
    # maps the internal severity type to the ones specific to this submitter
    # see the jira submitter for an example
    severity_name_map: Mapping[Severity, str]
    # number of steps, used to show submission progress
    # NOTE: you need to hard-code this for now
    steps: int

    # If the submitter requires the user to authenticate, provide a modal here
    # that will wait until the auth is ready
    # this modal should return a pair of (authType, bool)
    # where authType is actual auth object, bool is whether to cache this
    auth_modal: type[ModalScreen[tuple[TAuth, bool] | None]] | None = None
    # the actual auth object. Useful if the auth object needs to be reused
    # for every step in the submission process instead of just during init
    auth: TAuth | None = None
    # Should the credentials collected by auth_modal be cached?
    # if auth_modal is None, this does nothing
    allow_cache_credentials: bool = False
    # Whether this concrete submitter can safely upload all attachments in
    # parallel. If false, attachments will be uploaded sequentially
    allow_parallel_upload: bool = False
    # Whether this submitter implements attach_to_existing
    supports_attach: bool = False
    # number of AdvanceMessages yielded by attach_to_existing
    attach_steps: int = 0

    @abc.abstractmethod
    def submit(
        self, bug_report: BugReport
    ) -> Generator[str | AdvanceMessage, None, None]:
        """The main bug creation sequence

        :param bug_report: bug report to submit
        :yield: Intermediate results of each step. Concrete submitters decide
                what message to yield. The number of steps here should match
                the number in self.steps
        """

    def attach_to_existing(
        self, request: AttachmentRequest
    ) -> Generator[str | AdvanceMessage, None, None]:
        """Prepare to attach files/comments to an existing bug

        This is the counterpart of self.submit. After it finishes,
        self.upload_attachment, self.finalize and self.bug_url should all
        target the existing bug in request.bug_id

        :param request: what to attach and where
        :yield: Same as self.submit, but the number of AdvanceMessages should
                match self.attach_steps
        """
        raise NotImplementedError(
            f"{self.display_name or self.name} can't attach to existing bugs"
        )

    @abc.abstractmethod
    def bug_exists(self, bug_id: str) -> bool:
        pass

    @abc.abstractmethod
    def get_cached_credentials(self) -> TAuth | None:
        """
        Returns the cached credentials saved in the auth_modal

        Returning None will cause the submission progress screen to show
        self.auth_modal
        """

    def has_unfinished_submit(self) -> bool:
        """True if submit() raised after the bug was already created

        Callers that retry a failed submission (e.g. the MCP server) check
        this to call self.resume_submit() instead of self.submit(), which
        would file a duplicate bug. Submitters that create the bug in a
        single request can keep this default.
        """
        return False

    def resume_submit(self) -> Generator[str | AdvanceMessage, None, None]:
        """Finishes the steps a failed submit() didn't do on the created bug

        Only called when self.has_unfinished_submit() is True
        """
        yield from ()

    @abc.abstractmethod
    def upload_attachment(
        self, attachment_file: Path, filename: str | None = None
    ) -> str | None:
        """Uploads a single attachment file

        :param attachment_file: path to the file that we want to upload
        :param filename: if specified, this will be the filename that
                         appears in the target (i.e. Jira/LP/Local tar)
        :return: An optional success message
        """

    @abc.abstractmethod
    def finalize(self) -> str | None:
        """Finalize the submission, each submitter can decide what to do here

        This is useful if we need something to happen AFTER self.submit and
        all of the self.upload_attachment calls are done.
        """

    @property
    @abc.abstractmethod
    def bug_url(self) -> str:
        """
        Returns the url of the newly created bug, or the existing bug
        when attaching to one

        Concrete submitters should raise if the bug hasn't been created or if
        submit() failed
        """
