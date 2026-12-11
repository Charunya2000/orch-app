from setuptools import setup, find_packages

with open("README.md", "r", encoding="utf-8") as fh:
    long_description = fh.read()

setup(name='aiasstsvc',
      version='4.0.209',
      description='',
      author='Seshadri Yilayavilli',
      author_email='Seshadri.K.Yilayavilli@kp.org',
      long_description=long_description,
      long_description_content_type="text/markdown",
      python_requires=">=3.9",
      include_package_data=True,
      packages=find_packages(),
      package_data={
          "config.dev": ["config/dev/values.yml"],
          "app.MedicareCompanion": [
              "Job_Aids/*.json",
              "Job_Aids/*.txt",
              "Job_Aids/*.csv",
              "Job_Aids/*.xlsm",
              "Job_Aids/*.py",
          ],
      },
      url="https://artifactory-bluemix.kp.org/artifactory/pypi-local/",
      install_requires=["fastapi"],
      )
