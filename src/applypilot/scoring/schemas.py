"""Pydantic v2 schemas matching the Reactive Resume JSON format."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Website(BaseModel):
    """Website/URL link in Reactive Resume format."""

    model_config = ConfigDict(extra="allow")

    label: str = ""
    url: str = ""


class Basics(BaseModel):
    """Candidate basic contact and headline information."""

    model_config = ConfigDict(extra="allow")

    name: str = ""
    headline: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    website: Website = Field(default_factory=Website)


class Summary(BaseModel):
    """Resume summary section."""

    model_config = ConfigDict(extra="allow")

    title: str = "Summary"
    columns: int = 1
    hidden: bool = False
    content: str = ""


class SectionItem(BaseModel):
    """Individual item within a Reactive Resume section (experience, education, projects, skills, etc.)."""

    model_config = ConfigDict(extra="allow")

    id: str = ""
    hidden: bool = False
    # Experience / Education / Project fields
    company: str = ""
    position: str = ""
    institution: str = ""
    area: str = ""
    studyType: str = ""
    name: str = ""
    location: str = ""
    period: str = ""
    dates: str | dict[str, Any] = ""
    website: Website = Field(default_factory=Website)
    description: str = ""
    # Skills / Keywords fields
    keywords: list[str] = Field(default_factory=list)
    level: int | str = ""


class ResumeSection(BaseModel):
    """A named section in Reactive Resume (e.g., experience, education, skills, projects)."""

    model_config = ConfigDict(extra="allow")

    title: str = ""
    columns: int = 1
    hidden: bool = False
    items: list[SectionItem] = Field(default_factory=list)


class ReactiveResume(BaseModel):
    """Top-level Reactive Resume JSON schema."""

    model_config = ConfigDict(extra="allow")

    basics: Basics = Field(default_factory=Basics)
    summary: Summary = Field(default_factory=Summary)
    sections: dict[str, ResumeSection] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
