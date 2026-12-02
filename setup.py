#!/usr/bin/env python
import os

from setuptools import setup, find_packages

if os.path.exists("README.md"):
    long_description = open("README.md").read()
else:
    long_description = """Python wrapper for the Ultimate MCule API"""

setup(
    name="PyCule",
    use_scm_version=True,
    author="Warren Thompson",
    author_email="waztom@gmail.com",
    py_modules=["PyCule"],
    description="Python wrapper for the MCule Ultimate API",
    long_description=long_description,
    long_description_content_type="text/markdown",
    license="MIT",
    install_requires=[
        "requests>=2.24.0",
        "ratelimit>=2.2.1",
        "pandas>=2.0",
        "openpyxl>=3.1",
        "rdkit>=2023.9.1",
    ],
    packages=find_packages(),
    entry_points={
        "console_scripts": ["pycule-search=pycule.supplier_search:main"],
    },
    url="https://github.com/xchem/pycule.git",
    classifiers=[
        "Intended Audience :: Developers",
        "Intended Audience :: Science/Research",
        "License :: OSI Approved :: MIT License",
        "Programming Language :: Python :: 3.11",
        "Programming Language :: Python :: 3.12",   
        "Topic :: Software Development :: Libraries :: Python Modules",
    ],
)
