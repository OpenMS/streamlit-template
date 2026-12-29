# User Guide

Welcome to the OpenMS Streamlit Web Application! This guide will help you understand how to use our tools effectively.

## Advantages of OpenMS Web Apps

OpenMS web applications provide a user-friendly interface for accessing the powerful features of OpenMS. Here are a few advantages:
- **Accessibility**: Access powerful OpenMS algorithms and TOPP tools from any device with a web browser.
- **Ease of Use**: Simplified user interface makes it easy for both beginners and experts to perform complex analyses.
- **No Installation Required**: Use the tools without the need to install OpenMS locally, saving time and system resources.

## Workspaces

In the OpenMS web application, workspaces are designed to keep your analysis organized:
- **Workspace Specific Parameters and Files**: Each workspace stores parameters and files (uploaded input files and results from workflows).
- **Persistence**: Your workspaces and parameters are saved, so you can return to your analysis anytime and pick up where you left off. Simply bookmark the page!


### File Uploads
- **Online Mode**: You can upload only one file at a time. This helps manage server load and optimizes performance.

- **Local Mode**: Multiple file uploads are supported, giving you flexibility when working with large datasets. Additionally, the file size upload limit can be adjusted in the following ways:
  1. **Using `.streamlit/config.toml`**:
     - You can modify the `.streamlit/config.toml` file and set the `maxUploadSize` parameter to your desired value. By default, this is set to 200MB.
     - Example:
       ```toml
       [server]
       maxUploadSize = 500  # Set the upload limit to 500MB
       ```
  2. **Using CLI Command**:
     - You can customize the file size upload limit directly when running the application using the `--server.maxUploadSize` argument.
     - Example:
       ```bash
       python run_app.py --server.maxUploadSize 500
       ```
     - This sets the upload limit to 500MB for the current session.
     
- **Cloud data** and **Import from PRIDE**: the upload page of a workflow has three tabs, **Data on your computer**, **Cloud data** and **Import from PRIDE**. The import tabs take a link or a PRIDE accession instead of an upload. This is the way in for data that is too large for the browser upload or already sits in the cloud. Accepted links:
  - a file over HTTP(S), including presigned S3 links and Swift TempURLs to private objects;
  - a tar, tar.gz or zip archive (e.g. `https://a3s.fi/swift/v1/<bucket>/<name>.tar` on CSC Allas);
  - a public S3 or Swift folder (a link ending in `/`);
  - in **Import from PRIDE**, a PRIDE Archive dataset to reanalyse: its accession (`PXD000001`), its PRIDE or ProteomeXchange page, or its DOI (pasted in **Cloud data**, these work too). The mzML, Thermo RAW and FASTA files go to the matching upload; when a run is there both as mzML and as a RAW file, only the mzML is ticked at first. A workflow that takes RAW files converts them to mzML when it runs;
  - a Zenodo record or Figshare article (page link or DOI);
  - a OneDrive or SharePoint link shared with "Anyone with the link": files and folders from personal OneDrive (the `1drv.ms` link, or the `onedrive.live.com` address of the shared folder opened in the browser), single files from SharePoint / OneDrive for Business (their folders can only be read with a sign-in).

  **Look up** lists the files; when the server allows it, the files inside an archive are listed too, and only the ones you select are downloaded. Each file is matched to the upload that takes its type (a Bruker `.d` folder as a whole), and you can change that in the table. The import runs in the background: you can leave the page, and a cancelled or interrupted import continues where it stopped when you start it again. Archives the server cannot send in parts are downloaded whole, unpacked, and their files sorted by type.

  Operators configure it in `settings.json` under `data_import`: `enabled`, `max_download_gb_online` (largest import on a public server, default 50 GB), `allowed_hosts` (if set, only links to these hosts and their subdomains), `parallel_downloads` (files downloaded at once, default 4), `download_connections` (connections an import may open in all, default 8; a file of 128 MB or more is fetched in parts over several of them when its server allows it) and `pride_example` (the accession the PRIDE tab shows as its example, default `PXD000001`; set one that fits the app's data). On a public server, links to private or internal network addresses are refused.

- **Workspace Access**:
  - In online mode, workspaces are stored temporarily and will be cleared after seven days of inactivity.
  - In local mode, workspaces are saved on your local machine, allowing for persistent storage. Workspace directory can be specified in the `settings.json`. Defaults to `..` (parent directory).

## Experimental design

Workflows that compare samples show an **Experimental design** table on **Describe experiment** (tab **Samples and groups**), one row per selected input file:
- **Condition**: the group the file is compared as, for example *control* or *treated*. Files sorted into folders take their folder as condition; some workflows also read it from file names such as `ctrl_R1`, `ctrl_R2`, `drug_R1`. After you change a condition, **Take conditions from folders again** puts these suggestions back.
- **Replicate** and **Fraction**: the biological replicate within the condition, and the fraction number (1 for unfractionated samples).
- Cells can be edited directly or pasted from a spreadsheet. Notices below the table point out gaps, such as files without a condition, a file listed twice, or missing fractions.
- **Import a design** fills the table from a file: an OpenMS design (`design.tsv`), an SDRF file, MaxQuant's experimental design template (`experimentalDesignTemplate.txt`), or any tab- or comma-separated table with *File* and *Condition* columns (*Replicate* and *Fraction* optional). Files are matched by name, else by name without extension, so a design listing `run.raw` applies to `run.mzML`. Files the design does not list keep their row, and files it lists that are not selected are named in a notice.

The table is saved as the workflow's `experimental-design.tsv`, which the tools read when the workflow runs.

## Downloading Results

You can download the results of your analyses, including data, figures and tables, directly from the application:
- **Figures**: Click the camera icon button, appearing while hovering on the top right corner of the figure. Set the image format under **Settings** in the sidebar.
- **Tables**: Hover over a table and use the download icon at its top right corner to save it as *csv*. Tables with a **Download Table** button below them save as *tsv*.
- **Data**: The **Download** page of a workflow (**Export** in the desktop app) offers every result file, one at a time or all together as a ZIP. The desktop app copies the files to a folder you choose instead.

### Keeping several runs

Workflows that keep their runs store every analysis you start as its own result set, so changing a parameter and running again does not overwrite the earlier results:
- **Run page**: give the run a name before you start it (optional; runs are numbered otherwise).
- **Results pages**: the *Run* picker at the top chooses which run is shown. The choice applies to all results pages.
- **Download page**: lists every run with its start time and status. 👁️ shows it on the results pages, ✏️ renames it, 🕘 opens its **History**, 📦 packs its results, parameters and logs into a ZIP to download, 🗑️ deletes it.
- **History** (🕘): when the run started and ended and which run it follows, the settings that differ from the defaults, its processing report (Markdown or PDF) and its **Methods**. **Start again with these settings** opens the configure page with the run's files and settings; the next start makes a new run beside the old one.
- **Open a run from a ZIP** (Download page, or the Results page before the first run): adds a ZIP made with 📦 as a new run, with its results, parameters, logs and name, so a run can be passed to a colleague or moved to another installation. Unsafe ZIPs, such as ones with paths leading out of the run folder or symbolic links, are refused.

## Running a workflow

- **Start Workflow** on the Run page starts the analysis. While it runs, the page shows the tool that is running and its progress per file.
- **🔔 Notify me when it ends**: while a run is going, this button asks the browser for permission to notify you. When the run ends while you are in another tab, the tab title shows the outcome (✓ finished, ✗ failed, ■ cancelled), and, if you allowed notifications, a browser notification tells you as well.
- **Files a tool fails on**: some workflow steps go on without the files a tool cannot process, for example a cut-off mzML in a large study. The Run page then says how many files were left out, names each one with its error, and keeps the tool output in an expander.
- **Methods**: the **Methods** expander on the Run page holds a methods section for a publication: the input files, the app and OpenMS version, each tool in order and the parameters that differ from the defaults, followed by the references. Copy it or download it as text; the configure page offers the same as **📑 Methods** once a run has finished a tool. The text is a draft that says what was run, not why.

## Other OpenMS web apps

The sidebar box **Other OpenMS web apps**, and the front page, link to the other OpenMS web apps with a line on what each does.

## Getting Started

To get started:
1. Select or create a new workspace.
2. Upload your data file.
3. Set the necessary parameters for your analysis.
4. Run the analysis.
5. View and download your results.

For more detailed information on each step, refer to the specific sections of this guide.

## Parameter Presets

Parameter presets allow you to quickly apply optimized parameter configurations for common analysis scenarios. When available, preset buttons appear on the parameter configuration page.

### Using Presets

1. Navigate to the parameter configuration page
2. Look for the **Parameter Presets** section at the top of the parameter page
3. Hover over a preset button to see its description
4. Click a preset to apply its optimized parameters
5. A confirmation message will appear when the preset is applied

### What Presets Do

- Presets override specific tool parameters with pre-configured values
- Only the parameters defined in the preset are changed; other parameters remain at their current values
- You can still modify individual parameters after applying a preset
- Use **Load default parameters** to reset all parameters to their original defaults

### Your Own Presets

Under **Your Presets** you can save the current settings and reuse them later:

1. Set the parameters the way you want them
2. Open **💾 Save or delete a preset**, enter a name (and optionally a description) and click **Save current settings**
3. Your preset appears as a button next to the built-in ones; click it to restore those settings

A saved preset holds every setting on this page except the selected input files and the number of threads, and applying it restores all of them. Presets are saved in the workspace, so they stay available in later sessions of the same workspace.

Below the buttons, a line tells you which preset the current settings come from, or that you changed settings since applying it.