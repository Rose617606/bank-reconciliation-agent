# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Bank Reconciliation Agent — an agent-based system for automating bank reconciliation tasks.

> **Note:** This repository is currently empty (greenfield). Build commands, architecture, and conventions will be established as the project takes shape. Update this file as decisions are made.

## Development Workflow

See `.claude/instruction.md` for the full workflow rules. Key points:

- **小步开发**: Stop after each independent, verifiable unit of work. Prompt for commit confirmation before continuing.
- **Git commits**: Use Chinese commit messages, Conventional Commits format (`feat:`, `fix:`, `refactor:`, `docs:`, `test:`, `chore:`).
- **Auto-verify**: Run tests/linter before suggesting a commit. Fix failures first.
- **Task breakdown**: For complex features, suggest step-by-step breakdown before starting.

## Technical Conventions

- **Money**: All amount fields use `Decimal`, never `float`.
- **Reconciliation matching**: Must be traceable — record match basis and tolerance for every match.
- **Import formats**: Support CSV, OFX, QIF, bank API JSON. Auto-detect encoding (UTF-8, GBK, GB2312).
- **Difference tiers**: Auto-matched / Needs review / Unmatchable.
- **Audit log**: Every reconciliation operation records a full audit trail.

## Review Guidelines

See `.claude/rules/bank-reconciliation-finance-review.md` for domain-specific review criteria covering:
- Financial data correctness (Decimal precision, matching rules, balance continuity, uniqueness)
- Data import (format compatibility, encoding detection, data cleaning)
- Reconciliation flow (state machine, interrupt/resume)
- Security (file upload safety, sensitive data masking, tenant isolation)
- Audit trail completeness
