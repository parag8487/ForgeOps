// SPDX-License-Identifier: Apache-2.0
package workspace

import (
	"os"
	"path/filepath"
	"testing"
)

func TestADiskTheSystemAndThePlacesOfKeysAreNoProject(t *testing.T) {
	for _, folder := range []string{
		"", "shop", `C:\`, "c:", "/", `C:\Windows`, "c:/windows/System32", `C:\work\..\Windows`, `C:\Program Files (x86)\x`,
		`C:\Users`, `C:\Users\me\`, `C:\Users\me\.ssh`, `C:\Users\me\.AWS\sso`, "/home/me", "/root", "/etc/nginx", "/home/me/.ssh",
		`C:\Users\me\AppData\Roaming\gcloud`, `C:\Users\me\AppData\Local`,
	} {
		if Unfit(folder) == "" {
			t.Errorf("%q was taken", folder)
		}
	}
}

func TestTheFolderOfAProjectIsTaken(t *testing.T) {
	for _, folder := range []string{
		`C:\work`, `C:\Users\me\Downloads\New folder`, `C:\Users\me\windows`, `D:\windows-app`, "/home/me/shop", "/srv/shop",
		"/Users/me/shop", `C:\Users\me\AppData\Local\Temp\shop`, `C:\Users\me\Downloads\New folder/Portfolio`,
	} {
		if why := Unfit(folder); why != "" {
			t.Errorf("%q was refused: %s", folder, why)
		}
	}
}

func TestALinkDoesNotHideWhereItLeads(t *testing.T) {
	base := t.TempDir()
	keys, link := filepath.Join(base, ".ssh"), filepath.Join(base, "shop")
	if err := os.Mkdir(keys, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(keys, link); err != nil {
		t.Skip("this computer does not let a test make a link:", err)
	}
	if Led(link) == "" {
		t.Error("a link to a folder of keys was taken")
	}
	if why := Led(filepath.Join(base, "not there yet")); why != "" {
		t.Error(why)
	}
}
